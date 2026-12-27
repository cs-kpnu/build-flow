import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.db import transaction
from django.db.models import (
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    FloatField,
    Q,
    Sum,
)
from django.db.models.functions import Coalesce
from django.utils import timezone
from ..models import Transaction, Material, Order, OrderComment


class InsufficientStockError(Exception):
    """
    Помилка: недостатньо товару на складі для виконання операції.
    """

    def __init__(self, warehouse, material, requested_qty, available_qty):
        self.warehouse = warehouse
        self.material = material
        self.requested_qty = requested_qty
        self.available_qty = available_qty

        def fmt(value):
            return f"{value.normalize():f}".replace(".", ",")

        self.message = (
            f"Недостатньо на складі «{warehouse.name}»: {material.name}. "
            f"Потрібно {fmt(requested_qty)}, є {fmt(available_qty)} {material.unit}."
        )
        super().__init__(self.message)


def assert_stock_available(warehouse, material, requested_qty, *, allow_zero=True):
    """
    Перевіряє, чи достатньо товару на складі.
    Піднімає InsufficientStockError, якщо requested_qty > available_qty.
    """
    if requested_qty <= 0:
        if allow_zero:
            return
        # Якщо логіка забороняє нульові/від'ємні списання, можна додати валідацію тут
        pass

    # Розрахунок поточного залишку (IN - OUT - LOSS)
    # Фільтруємо транзакції, що відносяться до переміщень, через їх типи
    aggregates = Transaction.objects.filter(
        warehouse=warehouse, material=material
    ).aggregate(
        total_in=Sum("quantity", filter=Q(transaction_type="IN")),
        total_out=Sum("quantity", filter=Q(transaction_type__in=["OUT", "LOSS"])),
    )

    total_in = aggregates["total_in"] or Decimal("0.000")
    total_out = aggregates["total_out"] or Decimal("0.000")

    available_qty = total_in - total_out

    if requested_qty > available_qty:
        raise InsufficientStockError(warehouse, material, requested_qty, available_qty)


def to_decimal(value, places=3):
    """
    Безпечно конвертує значення в Decimal.
    places: кількість знаків після коми для округлення (3 для кількості, 2 для ціни).
    """
    if value is None:
        return Decimal("0")

    if isinstance(value, Decimal):
        d = value
    else:
        try:
            d = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0")

    quantizer = Decimal("1").scaleb(-places)
    try:
        return d.quantize(quantizer, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return Decimal("0")


class InvalidQuantityError(ValueError):
    """Помилка: некоректна кількість (від'ємна або нульова)."""

    pass


class InvalidPriceError(ValueError):
    """Помилка: некоректна ціна (від'ємна)."""

    pass


def create_incoming(
    material,
    warehouse,
    quantity,
    user,
    price=None,
    description="",
    date=None,
    photo=None,
):
    """
    Реєструє прихід матеріалу на склад (Закупівля / Введення залишків).
    Тип транзакції: IN.
    """
    if date is None:
        date = timezone.localdate()

    qty_dec = to_decimal(quantity, places=3)

    # Валідація кількості
    if qty_dec <= 0:
        raise InvalidQuantityError(f"Кількість має бути додатною, отримано: {qty_dec}")

    if price is None:
        price_dec = Decimal("0.00")
    else:
        price_dec = to_decimal(price, places=2)
        # Валідація ціни
        if price_dec < 0:
            raise InvalidPriceError(
                f"Ціна не може бути від'ємною, отримано: {price_dec}"
            )

    # IN не вимагає перевірки залишків
    txn = Transaction.objects.create(
        transaction_type="IN",
        material=material,
        warehouse=warehouse,
        quantity=qty_dec,
        price=price_dec,
        created_by=user,
        description=description,
        date=date,
        photo=photo,
    )

    if price_dec > 0:
        material.update_material_avg_price()

    return txn


def create_writeoff(
    material,
    warehouse,
    quantity,
    user,
    transaction_type="OUT",
    description="",
    date=None,
    stage=None,
    photo=None,
    reason=None,
):
    """
    Реєструє списання матеріалу (Витрата на роботи або Втрати).
    Тип транзакції: OUT або LOSS.
    """
    if date is None:
        date = timezone.localdate()

    if reason:
        transaction_type = reason

    qty_dec = to_decimal(quantity, places=3)

    # Валідація кількості
    if qty_dec <= 0:
        raise InvalidQuantityError(f"Кількість має бути додатною, отримано: {qty_dec}")

    with transaction.atomic():
        # Блокуємо матеріал, щоб уникнути race condition при паралельних списаннях
        Material.objects.select_for_update().get(pk=material.pk)
        assert_stock_available(warehouse, material, qty_dec)

        price_dec = material.current_avg_price

        txn = Transaction.objects.create(
            transaction_type=transaction_type,  # 'OUT' або 'LOSS'
            material=material,
            warehouse=warehouse,
            quantity=qty_dec,
            price=price_dec,
            created_by=user,
            description=description,
            date=date,
            stage=stage,
            photo=photo,
        )

    return txn


@transaction.atomic
def create_transfer(
    user,
    material,
    source_warehouse,
    target_warehouse,
    quantity,
    description="",
    date=None,
):
    """
    Переміщення між складами.
    Створює дві транзакції (OUT + IN) пов'язані одним transfer_group_id.
    Повертає group_id (UUID).
    """
    if date is None:
        date = timezone.localdate()

    group_id = uuid.uuid4()
    qty_dec = to_decimal(quantity, places=3)

    # Захист на рівні сервісу (форма теж це перевіряє): від'ємна кількість
    # перетворила б переміщення на прихід на складі-джерелі.
    if qty_dec <= 0:
        raise InvalidQuantityError(f"Кількість має бути додатною, отримано: {qty_dec}")
    if source_warehouse.pk == target_warehouse.pk:
        raise ValueError("Склад-джерело і призначення не можуть співпадати.")

    # Блокуємо матеріал, щоб уникнути race condition при паралельних трансферах
    Material.objects.select_for_update().get(pk=material.pk)

    # Валідація залишків на джерелі
    assert_stock_available(source_warehouse, material, qty_dec)

    price_dec = material.current_avg_price

    # 1. Списання з джерела (OUT)
    Transaction.objects.create(
        transaction_type="OUT",
        warehouse=source_warehouse,
        material=material,
        quantity=qty_dec,
        price=price_dec,
        created_by=user,
        date=date,
        description=f"Переміщення на {target_warehouse.name}. {description}",
        transfer_group_id=group_id,
    )

    # 2. Прихід на призначення (IN)
    Transaction.objects.create(
        transaction_type="IN",
        warehouse=target_warehouse,
        material=material,
        quantity=qty_dec,
        price=price_dec,
        created_by=user,
        date=date,
        description=f"Отримано з {source_warehouse.name}. {description}",
        transfer_group_id=group_id,
    )

    return group_id


class StaleReceiptError(ValueError):
    """Заявку вже оновив інший прийом (повторне натискання або інша людина)."""


def receipt_state(order):
    """
    Скільки вже прийнято по заявці загалом. Кожен прийом збільшує це число, тому
    форма передає його назад, і повторне надсилання тієї ж форми не зарахує товар двічі.
    """
    return order.items.aggregate(s=Sum("quantity_fact"))["s"] or Decimal("0.000")


def _lock_order_for_receipt(order, expected_received=None):
    """Блокує рядок заявки й перевіряє, що її ще можна приймати."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status == "completed":
        raise ValueError(f"Заявку #{order.pk} вже прийнято.")
    if order.status == "rejected":
        raise ValueError(f"Заявку #{order.pk} відхилено.")
    if expected_received is not None and expected_received != receipt_state(order):
        raise StaleReceiptError(
            f"По заявці #{order.pk} щойно вже провели прийом. Перевірте, що залишилось."
        )
    return order


@transaction.atomic
def process_order_receipt(
    order,
    items_data,
    user,
    proof_photo=None,
    comment="",
    close_order=False,
    expected_received=None,
    waybill_number="",
):
    """
    Прийом товарів по заявці.
    items_data: dict {item_id: скільки привезли цього разу}

    Поставка може прийти частинами: прийняте додається до quantity_fact, а заявка
    лишається відкритою, доки не привезли все. close_order=True закриває її, навіть
    якщо решти не буде.

    ВАЖЛИВО: Спочатку валідуємо ВСІ позиції, потім створюємо транзакції.
    Це запобігає частковому прийому при помилці валідації.
    """
    import logging

    logger = logging.getLogger("warehouse")

    # Блокуємо рядок заявки щоб уникнути дублювання при паралельних запитах
    order = _lock_order_for_receipt(order, expected_received)
    if order.source_warehouse:
        # Прийом списує товар з іншого складу, тож блокуємо матеріали, як і списання
        _lock_materials(order.items.values("material"))

    transfer_group_id = None
    if order.source_warehouse:
        transfer_group_id = uuid.uuid4()

    # === ФАЗА 1: Валідація всіх позицій ===
    validated_items = []

    # Скільки кожного матеріалу забираємо з джерела: він може стояти в заявці двічі
    needed = {}

    # select_related щоб уникнути N lazy-load запитів до material у циклі
    order_items = list(order.items.select_related("material"))
    for item in order_items:
        qty_raw = items_data.get(item.id) or items_data.get(str(item.id))

        if qty_raw is None:
            logger.debug(
                f"process_order_receipt: позиція #{item.id} відсутня в items_data, пропускаємо"
            )
            continue

        qty_dec = to_decimal(qty_raw, places=3)
        if qty_dec <= 0:
            logger.debug(
                f"process_order_receipt: позиція #{item.id} має нульову кількість, пропускаємо"
            )
            continue

        # Якщо це переміщення, перевіряємо залишки на джерелі
        if order.source_warehouse:
            needed[item.material_id] = needed.get(item.material_id, 0) + qty_dec
            assert_stock_available(
                order.source_warehouse, item.material, needed[item.material_id]
            )

        # Визначаємо ціну
        price_dec = Decimal("0.00")
        if order.source_warehouse:
            price_dec = item.material.current_avg_price
        else:
            if item.supplier_price is not None:
                price_dec = item.supplier_price

        validated_items.append(
            {
                "item": item,
                "qty_dec": qty_dec,
                "price_dec": price_dec,
            }
        )

    # Порожній прийом дозволений лише щоб закрити заявку, частину якої вже прийняли
    closing_rest = close_order and any(item.quantity_fact for item in order_items)
    if not validated_items and not closing_rest:
        raise ValueError("Жодну позицію не прийнято. Перевірте введені кількості.")

    # === ФАЗА 2: Batch-операції (замість N окремих INSERT/UPDATE) ===
    today = timezone.localdate()
    description = comment or f"Прийом по заявці #{order.id}"
    materials_to_update_price = set()

    # Готуємо списки для bulk-операцій
    items_to_update = []  # OrderItem.quantity_fact
    txns_to_create = []  # Transaction objects

    for vi in validated_items:
        item = vi["item"]
        qty_dec = vi["qty_dec"]
        price_dec = vi["price_dec"]

        # Додаємо до прийнятого раніше (поставка може прийти частинами)
        item.quantity_fact = (item.quantity_fact or Decimal("0.000")) + qty_dec
        items_to_update.append(item)

        # IN-транзакція на цільовий склад
        txns_to_create.append(
            Transaction(
                transaction_type="IN",
                warehouse=order.warehouse,
                material=item.material,
                quantity=qty_dec,
                price=price_dec,
                created_by=user,
                order=order,
                date=today,
                transfer_group_id=transfer_group_id,
                photo=proof_photo,
                waybill_number=waybill_number,
                description=description,
            )
        )

        # OUT-транзакція з джерела (для переміщень)
        if order.source_warehouse and transfer_group_id:
            txns_to_create.append(
                Transaction(
                    transaction_type="OUT",
                    warehouse=order.source_warehouse,
                    material=item.material,
                    quantity=qty_dec,
                    price=price_dec,
                    created_by=user,
                    order=order,
                    date=today,
                    transfer_group_id=transfer_group_id,
                    description=f"Переміщення по заявці #{order.id} на {order.warehouse.name}",
                )
            )

        if not order.source_warehouse and price_dec > 0:
            materials_to_update_price.add(item.material)

    # 1 UPDATE замість N UPDATE-ів
    from warehouse.models import OrderItem

    OrderItem.objects.bulk_update(items_to_update, ["quantity_fact"])

    # 1 INSERT замість N INSERT-ів
    created_transactions = Transaction.objects.bulk_create(txns_to_create)

    # Оновлюємо середні ціни (один запит на унікальний матеріал)
    for material in materials_to_update_price:
        material.update_material_avg_price()

    # === ФАЗА 3: Оновлення статусу заявки ===
    # Закриваємо, лише коли привезли все або решти вже не чекають
    if close_order or all(item.quantity_remaining <= 0 for item in order_items):
        order.status = "completed"
    order._actor = user

    if proof_photo and hasattr(order, "proof_photo"):
        try:
            order.proof_photo = proof_photo
            order.save()
        except (IOError, OSError) as e:
            # Логуємо помилку збереження фото, але зберігаємо статус
            logger.warning(f"Failed to save proof_photo for order #{order.id}: {e}")
            order.save(update_fields=["status", "updated_at"])
    else:
        order.save(update_fields=["status", "updated_at"])

    return created_transactions


@transaction.atomic
def refuse_order_delivery(
    order,
    user,
    proof_photo=None,
    comment="",
    expected_received=None,
    waybill_number="",
):
    """
    Відмова від поставки: на склад нічого не зараховується.
    Якщо раніше нічого не прийняли, заявка стає відхиленою. Якщо частину вже
    прийняли, вона лишається на складі, а заявка закривається.
    """
    order = _lock_order_for_receipt(order, expected_received)

    partly_received = receipt_state(order) > 0
    order.status = "completed" if partly_received else "rejected"
    order._actor = user
    if proof_photo:
        order.proof_photo = proof_photo
    order.save()

    reason = comment.strip() or "Без пояснення"
    title = (
        "🚫 Від решти поставки відмовились"
        if partly_received
        else "🚫 Поставку повернуто"
    )
    # Руху товару немає, тож номер документа лишається в історії заявки
    document = f" ТТН № {waybill_number}." if waybill_number else ""
    OrderComment.objects.create(
        order=order, author=user, text=f"{title}.{document} Причина: {reason}"
    )
    return order


def order_deliveries(order):
    """
    Прийняті поставки заявки, найдавніші перші. Кожна: коли, хто прийняв, номер ТТН,
    фото й рядки приходу. Позиції одного прийому записуються разом, тож сусідні
    рядки з тим самим документом і людиною, створені майже одночасно, є однією поставкою.
    """
    deliveries = []
    rows = (
        order.transactions.filter(transaction_type="IN")
        .select_related("material", "created_by")
        .order_by("created_at", "pk")
    )
    for txn in rows:
        key = (txn.created_by_id, txn.waybill_number, txn.description)
        last = deliveries[-1] if deliveries else None
        if (
            last
            and last["key"] == key
            and txn.created_at - last["rows"][-1].created_at < timedelta(seconds=10)
        ):
            last["rows"].append(txn)
        else:
            deliveries.append(
                {
                    "key": key,
                    "received_at": txn.created_at,
                    "received_by": txn.created_by,
                    "waybill_number": txn.waybill_number,
                    "photo": txn.photo,
                    "rows": [txn],
                }
            )
    return deliveries


def low_stock_materials():
    """
    Матеріали, яких на всіх складах разом лишилося не більше мінімуму, з полем stock.
    Найгірші (найменша частка від мінімуму) йдуть першими. Матеріал, що закінчився,
    лишається в списку, а той, якого ще ніколи не було на складі, — ні.
    """
    live = Q(transactions__is_deleted=False)

    def total(*types):
        return Coalesce(
            Sum(
                "transactions__quantity",
                filter=live & Q(transactions__transaction_type__in=types),
            ),
            Decimal("0"),
            output_field=DecimalField(max_digits=20, decimal_places=3),
        )

    return (
        Material.objects.filter(min_limit__gt=0)
        .annotate(
            moves=Count("transactions", filter=live),
            stock=total("IN") - total("OUT", "LOSS"),
        )
        .filter(moves__gt=0, stock__lte=F("min_limit"))
        .annotate(
            left_share=ExpressionWrapper(
                F("stock") / F("min_limit"), output_field=FloatField()
            )
        )
        .order_by("left_share", "name")
    )


# ==============================================================================
# КОШИК: видалення та відновлення транзакцій без порушення залишків
# ==============================================================================


class BrokenTransferError(ValueError):
    """Від переміщення лишилася тільки частина, повернути його не можна."""


def _lock_materials(ids):
    """Блокує матеріали в сталому порядку, щоб паралельні операції не заклинили."""
    list(Material.objects.select_for_update().filter(pk__in=ids).order_by("pk"))


def _refresh_avg_prices(txns):
    """Видалений чи повернений прихід змінює середню ціну закупівлі."""
    materials = {
        t.material_id: t.material
        for t in txns
        if t.transaction_type == "IN" and not t.transfer_group_id and t.price > 0
    }
    for pk in sorted(materials):
        materials[pk].update_material_avg_price()


def _check_transfer_is_whole(txns):
    """
    Скільки прибуло на один склад, стільки має піти з іншого. Якщо другу половину
    вже видалено назавжди, повернення створило б або знищило товар.
    """
    balance = {}
    for t in txns:
        if t.transfer_group_id:
            effect = t.quantity if t.transaction_type == "IN" else -t.quantity
            balance[t.material_id] = balance.get(t.material_id, 0) + effect
    if any(balance.values()):
        raise BrokenTransferError(
            "Другу половину цього переміщення вже видалено назавжди."
        )


def _lock_related(txn, manager):
    """
    Транзакція разом з парною половиною переміщення. Матеріали блокуємо і лише тоді
    читаємо: паралельний запит міг уже щось видалити чи повернути.
    """
    if txn.transfer_group_id:
        related = manager.filter(transfer_group_id=txn.transfer_group_id)
    else:
        related = manager.filter(pk=txn.pk)
    _lock_materials(related.values("material"))
    return list(related.select_related("material", "warehouse").order_by("pk"))


def _check_balance_after(changes):
    """
    changes: {(warehouse, material): delta} — на скільки зміниться залишок.
    Піднімає InsufficientStockError, якщо залишок стане від'ємним.
    """
    for (warehouse, material), delta in changes.items():
        if delta < 0:
            assert_stock_available(warehouse, material, -delta)


def _balance_delta(txns, sign):
    """Як зміниться залишок, якщо транзакції прибрати (sign=-1) чи повернути (sign=+1)."""
    changes = {}
    for t in txns:
        key = (t.warehouse, t.material)
        effect = t.quantity if t.transaction_type == "IN" else -t.quantity
        changes[key] = changes.get(key, Decimal("0")) + sign * effect
    return changes


@transaction.atomic
def soft_delete_transaction(txn):
    """
    Переносить транзакцію в кошик. Переміщення переноситься цілком (обидві половини),
    а прихід, який уже витрачено, видалити не можна: залишок став би від'ємним.
    Повертає список перенесених транзакцій.
    """
    txns = _lock_related(txn, Transaction.objects)
    _check_balance_after(_balance_delta(txns, -1))
    for t in txns:
        t.delete()
    _refresh_avg_prices(txns)
    return txns


@transaction.atomic
def restore_transaction(txn):
    """
    Повертає транзакцію з кошика (переміщення — цілком). Списання не повертається,
    якщо на складі вже немає стільки товару.
    """
    related = _lock_related(txn, Transaction.all_objects)
    _check_transfer_is_whole(related)
    txns = [t for t in related if t.is_deleted]
    _check_balance_after(_balance_delta(txns, +1))
    for t in txns:
        t.restore()
    _refresh_avg_prices(txns)
    return txns


@transaction.atomic
def purge_transaction(txn):
    """
    Видаляє транзакцію з кошика назавжди. Переміщення видаляється цілком, інакше
    з другої половини можна було б відновити товар, якого немає.
    Повертає номери видалених транзакцій.
    """
    txns = [t for t in _lock_related(txn, Transaction.all_objects) if t.is_deleted]
    ids = [t.pk for t in txns]
    for t in txns:
        t.hard_delete()
    return ids
