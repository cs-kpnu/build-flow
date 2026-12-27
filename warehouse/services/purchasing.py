"""
Закупівля по заявці: постачальник і ціна позицій, розділення між постачальниками.
"""

from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction

from ..models import Material, Order, OrderComment, SupplierPrice, Transaction
from .pricing import refresh_material_price

ZERO = Decimal("0.00")

# Після відправлення або прийому ділити заявку вже пізно
SPLITTABLE_STATUSES = ("new", "rfq", "approved", "purchasing")


class PurchaseError(ValueError):
    """Дію із закупівлею виконати не можна, текст показуємо користувачу."""


def can_edit_prices(order):
    """Переміщення між складами закупівельної ціни не має, а відхилена заявка закрита."""
    return not order.source_warehouse_id and order.status != "rejected"


def can_split(order):
    return not order.source_warehouse_id and order.status in SPLITTABLE_STATUSES


def receipts_without_price():
    """
    Приходи по заявках, проведені по 0 грн, бо ціни ще не знали.
    Вони занижують вартість залишків і не входять у середню ціну.
    """
    return Transaction.objects.filter(
        transaction_type="IN",
        order__isnull=False,
        order__is_deleted=False,
        order__source_warehouse__isnull=True,
        transfer_group_id__isnull=True,
        price=0,
    )


def _received_prices(items):
    """
    Ціна прийнятого товару: {material_id: ціна або None, якщо вона невідома}.
    Транзакція не посилається на позицію, тож якщо матеріал стоїть у заявці кілька
    разів з різними цінами, беремо середньозважену: загальна сума лишається правильною.
    """
    groups = {}
    for item in items:
        if item.quantity_fact:
            groups.setdefault(item.material_id, []).append(item)

    prices = {}
    for material_id, group in groups.items():
        if any(i.supplier_price is None for i in group):
            prices[material_id] = None
            continue
        total = sum(i.quantity_fact * i.supplier_price for i in group)
        received = sum(i.quantity_fact for i in group)
        prices[material_id] = (total / received).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return prices


def _reprice_receipts(order, before, after):
    """
    Переносить ціну в уже проведені приходи заявки. Повертає, скільки їх змінено.

    Приходи по 0 грн отримують ціну завжди. Приходи зі старою ціною — лише в закритій
    заявці: там зміна може бути тільки виправленням. У відкритій нова ціна може
    стосуватися решти поставки, тож прийняте раніше не чіпаємо.
    """
    repriced = 0
    for material_id in sorted(after):
        price = after[material_id]
        if price is None:
            continue
        outdated = [ZERO]
        if order.status == "completed" and before.get(material_id):
            outdated.append(before[material_id])
        # all_objects: прихід у кошику теж виправляємо, бо його можуть відновити
        changed = (
            Transaction.all_objects.filter(
                order=order,
                material_id=material_id,
                transaction_type="IN",
                transfer_group_id__isnull=True,
                price__in=outdated,
            )
            .exclude(price=price)
            .update(price=price)
        )
        if changed:
            refresh_material_price(Material.objects.get(pk=material_id))
            repriced += changed
    return repriced


def _remember_price(item):
    if item.supplier_id and item.supplier_price is not None:
        SupplierPrice.objects.update_or_create(
            supplier_id=item.supplier_id,
            material_id=item.material_id,
            defaults={"price": item.supplier_price},
        )


def _money(value):
    return "—" if value is None else f"{value:.2f}"


@transaction.atomic
def save_order_prices(order, entries, remember=False):
    """
    Записує постачальника й ціну позицій.
    entries: {item_id: (Supplier або None, Decimal або None)}
    remember: оновити прайс постачальника, щоб наступного разу ціна підставилась сама.

    Повертає (зміни для журналу аудиту, скільки приходів отримали ціну).
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    if not can_edit_prices(order):
        raise PurchaseError("У цій заявці ціни не змінюються.")

    items = list(order.items.select_related("material", "supplier").order_by("pk"))
    before = _received_prices(items)
    changes = {}

    for item in items:
        if item.pk not in entries:
            continue
        supplier, price = entries[item.pk]
        if price is None and item.supplier_price is not None and item.quantity_fact:
            raise PurchaseError(
                f"{item.material.name}: товар уже прийнято по "
                f"{_money(item.supplier_price)} грн. Ціну можна змінити, але не прибрати."
            )
        if supplier != item.supplier:
            changes[f"supplier_{item.pk}"] = {
                "old": item.supplier.name if item.supplier else "—",
                "new": supplier.name if supplier else "—",
                "label": f"Постачальник: {item.material.name}",
            }
        if price != item.supplier_price:
            changes[f"price_{item.pk}"] = {
                "old": _money(item.supplier_price),
                "new": _money(price),
                "label": f"Ціна: {item.material.name}",
            }
        item.supplier = supplier
        item.supplier_price = price
        item.save(update_fields=["supplier", "supplier_price"])
        if remember:
            _remember_price(item)

    return changes, _reprice_receipts(order, before, _received_prices(items))


def _assign_supplier(item, supplier):
    """Призначає постачальника й підставляє ціну з його прайсу."""
    if item.supplier_id != supplier.pk:
        # Попередня ціна була від іншого постачальника
        item.supplier = supplier
        item.supplier_price = None
    if item.supplier_price is None:
        item.supplier_price = (
            SupplierPrice.objects.filter(supplier=supplier, material=item.material)
            .values_list("price", flat=True)
            .first()
        )


@transaction.atomic
def split_order(order, choices, user):
    """
    Розділяє заявку: позиції кожного постачальника йдуть в окрему заявку.
    choices: {item_id: Supplier}. Позиції, яких тут немає, лишаються в основній.

    Якщо постачальника вибрали для всіх позицій, перший лишається в основній заявці,
    щоб вона не спорожніла. Нові заявки зберігають статус: погоджене вже погоджено.
    Повертає список нових заявок.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    if not can_split(order):
        raise PurchaseError(
            f"Заявку #{order.pk} не можна розділити: {order.get_status_display()}."
        )
    items = list(order.items.select_related("material").order_by("pk"))
    if any(item.quantity_fact for item in items):
        raise PurchaseError(
            "Частину заявки вже прийнято на склад, розділити її не можна."
        )

    groups = {}
    for item in items:
        supplier = choices.get(item.pk)
        if supplier:
            _assign_supplier(item, supplier)
            groups.setdefault(supplier, []).append(item)

    moving = list(groups)
    if sum(len(group) for group in groups.values()) == len(items):
        moving = moving[1:]

    created = []
    for supplier, group in groups.items():
        if supplier in moving:
            new_order = Order.objects.create(
                warehouse=order.warehouse,
                created_by=order.created_by,
                status=order.status,
                priority=order.priority,
                expected_date=order.expected_date,
                request_photo=order.request_photo.name,
                note=order.note,
            )
            OrderComment.objects.create(
                order=new_order,
                author=user,
                text=f"✂️ Відділено від заявки #{order.pk}. Постачальник: {supplier.name}.",
            )
            created.append(new_order)
            for item in group:
                item.order = new_order
        for item in group:
            item.save(update_fields=["order", "supplier", "supplier_price"])

    if created:
        numbers = ", ".join(f"#{o.pk}" for o in created)
        OrderComment.objects.create(
            order=order, author=user, text=f"✂️ Частину позицій перенесено: {numbers}."
        )
    return created
