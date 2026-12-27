import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.db import transaction
from django.db.models import (
    Q,
    Sum,
)
from django.utils import timezone
from ..models import Transaction, Material, Order, OrderComment, OrderItem
from .pricing import refresh_material_price


def format_qty(value):
    """Кількість для повідомлень: без зайвих нулів, з комою."""
    return f"{value.normalize():f}".replace(".", ",")


class InsufficientStockError(Exception):
    """
    Помилка: недостатньо товару на складі для виконання операції.
    """

    def __init__(self, warehouse, material, requested_qty, available_qty):
        self.warehouse = warehouse
        self.material = material
        self.requested_qty = requested_qty
        self.available_qty = available_qty

        self.message = (
            f"Недостатньо на складі «{warehouse.name}»: {material.name}. "
            f"Потрібно {format_qty(requested_qty)}, є {format_qty(available_qty)} "
            f"{material.unit}."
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


@transaction.atomic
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

    # IN не вимагає перевірки залишків. Матеріал блокуємо до запису: інакше два
    # паралельні приходи чекали б одне на одного, перераховуючи середню ціну
    lock_materials([material.pk])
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

    if price_dec > 0 or date < timezone.localdate():
        refresh_material_price(material)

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
        # Блокуємо матеріал, щоб уникнути race condition при паралельних списаннях.
        # Ціну беремо із заблокованого рядка: паралельний прихід міг її змінити
        locked = Material.objects.select_for_update().get(pk=material.pk)
        assert_stock_available(warehouse, material, qty_dec)

        price_dec = locked.current_avg_price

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
        if date < timezone.localdate():
            _price_backdated(txn)

    return txn


def _price_backdated(txn):
    """
    Списання заднім числом коштує стільки, скільки товар коштував тоді, а те, що
    лишилося після нього, могло подорожчати чи подешевшати.
    """
    average = txn.price
    Transaction.objects.filter(pk=txn.pk).update(price=0)
    refresh_material_price(txn.material)
    txn.refresh_from_db(fields=["price"])
    if not txn.price and average:
        # Закупівель із ціною немає, є лише ціна з довідника
        txn.price = average
        txn.save(update_fields=["price"])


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
    locked = Material.objects.select_for_update().get(pk=material.pk)

    # Валідація залишків на джерелі
    assert_stock_available(source_warehouse, material, qty_dec)

    price_dec = locked.current_avg_price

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
    # Прийом змінює середню ціну, а переміщення ще й списує товар з іншого складу
    lock_materials(order.items.values("material"))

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
    OrderItem.objects.bulk_update(items_to_update, ["quantity_fact"])

    # 1 INSERT замість N INSERT-ів
    created_transactions = Transaction.objects.bulk_create(txns_to_create)

    # Оновлюємо середні ціни (один запит на унікальний матеріал)
    for material in sorted(materials_to_update_price, key=lambda m: m.pk):
        refresh_material_price(material)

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


# ==============================================================================
# ВИПРАВЛЕННЯ, КОШИК І ВІДНОВЛЕННЯ операцій без порушення залишків і заявок
# ==============================================================================


class BrokenTransferError(ValueError):
    """Від переміщення лишилася тільки частина, повернути його не можна."""


def lock_materials(ids):
    """Блокує матеріали в сталому порядку, щоб паралельні операції не заклинили."""
    list(Material.objects.select_for_update().filter(pk__in=ids).order_by("pk"))


def _refresh_avg_prices(txns):
    """
    Зміна, видалення чи повернення будь-якої операції змінює залишок, а з ним і те,
    з чим змішалися пізніші закупівлі.
    """
    materials = {t.material_id: t.material for t in txns}
    for pk in sorted(materials):
        refresh_material_price(materials[pk])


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
    Транзакція разом з парною половиною переміщення. Заявку й матеріали блокуємо (у тому
    ж порядку, що й прийом) і лише тоді читаємо: паралельний запит міг уже щось змінити.
    """
    if txn.order_id:
        list(Order.all_objects.select_for_update().filter(pk=txn.order_id))
    if txn.transfer_group_id:
        related = manager.filter(transfer_group_id=txn.transfer_group_id)
    else:
        related = manager.filter(pk=txn.pk)
    lock_materials(related.values("material"))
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


def _is_fully_received(items):
    return bool(items) and all(item.quantity_remaining <= 0 for item in items)


def _set_order_status(order, status, user):
    if order.status != status:
        order.status = status
        order._actor = user
        order.save(update_fields=["status", "updated_at"])


def close_if_fully_received(order, user):
    """Після зменшення плану чекати може бути вже нічого: тоді заявка закривається."""
    items = list(order.items.all())
    if _is_fully_received(items) and any(i.quantity_fact for i in items):
        _set_order_status(order, "completed", user)


def _spread_received(items, delta):
    """
    Змінює прийняту кількість позицій одного матеріалу на delta. Він може стояти в заявці
    двічі, а транзакція не посилається на позицію: зайве знімаємо спершу там, де прийнято
    понад план, а додаємо спершу туди, де ще чекають.
    """
    if delta < 0:
        for floor in ("quantity", None):
            for item in reversed(items):
                keep = getattr(item, floor) if floor else 0
                cut = min(max(item.quantity_fact - keep, 0), -delta)
                item.quantity_fact -= cut
                delta += cut
    else:
        for item in items:
            add = min(item.quantity_remaining, delta)
            item.quantity_fact += add
            delta -= add
        items[-1].quantity_fact += delta


def _sync_order_with_receipts(txns, user, note):
    """
    Прийняте в заявці завжди дорівнює її приходам, тож після виправлення, видалення чи
    повернення приходу перераховуємо позиції й статус. note потрапляє в історію заявки,
    щоб прораб бачив, що змінилося.
    """
    receipts = [t for t in txns if t.order_id and t.transaction_type == "IN"]
    if not receipts:
        return
    order = Order.all_objects.get(pk=receipts[0].order_id)
    items = list(order.items.order_by("pk"))
    was_full = _is_fully_received(items)

    for material_id in {t.material_id for t in receipts}:
        same = [i for i in items if i.material_id == material_id]
        if not same:
            continue
        received = Transaction.objects.filter(
            order=order, material_id=material_id, transaction_type="IN"
        ).aggregate(s=Sum("quantity"))["s"] or Decimal("0.000")
        _spread_received(same, received - sum(i.quantity_fact for i in same))
    OrderItem.objects.bulk_update(items, ["quantity_fact"])

    is_full = _is_fully_received(items)
    any_received = any(i.quantity_fact for i in items)
    if order.status == "completed":
        # Заявку, закриту з прапорцем «решти не буде», знову не відкриваємо
        if not any_received or (was_full and not is_full):
            _set_order_status(order, "transit", user)
    elif any_received and (is_full or order.status == "rejected"):
        _set_order_status(order, "completed", user)

    if user:
        rows = "; ".join(
            f"{t.material.name}, {format_qty(t.quantity)} {t.material.unit}"
            for t in receipts
        )
        OrderComment.objects.create(
            order=order, author=user, text=note.format(rows=rows)
        )


def _transfer_pair(txn, related):
    """
    Друга половина переміщення того самого матеріалу. В одному прийомі переміщення може
    бути кілька матеріалів, а половини одного рядка записані поруч.
    """
    halves = [
        t
        for t in related
        if t.material_id == txn.material_id
        and t.transaction_type != txn.transaction_type
        and t.quantity == txn.quantity
    ]
    if not halves:
        raise BrokenTransferError(
            "Другу половину цього переміщення не знайдено, змінити його не можна."
        )
    return min(halves, key=lambda t: abs(t.pk - txn.pk))


def has_own_price(txn):
    """Прихід, ціну якого вписали в ньому самому, а не в заявці."""
    return (
        txn.transaction_type == "IN" and not txn.order_id and not txn.transfer_group_id
    )


@transaction.atomic
def correct_transaction(txn, user, quantity, date, reason="", price=None):
    """
    Виправляє кількість, дату і ціну вже проведеної операції. Ціну (якщо її передано)
    можна змінити лише в приході без заявки: решта бере її із заявки або із середньої.
    У переміщення змінюються обидві половини, у приходу по заявці — прийняте в ній. Якщо
    товар уже витрачено і залишок став би від'ємним, піднімає InsufficientStockError.
    Повертає зміни для журналу аудиту (порожньо, якщо нічого не змінилося).
    """
    related = _lock_related(txn, Transaction.objects)
    current = next((t for t in related if t.pk == txn.pk), None)
    if current is None:
        raise ValueError("Цю операцію вже видалено.")

    quantity = to_decimal(quantity, places=3)
    if quantity <= 0:
        raise InvalidQuantityError("Кількість має бути більшою за нуль.")

    old_quantity, old_date = current.quantity, current.date
    changes = {}
    if quantity != old_quantity:
        changes["quantity"] = {
            "old": format_qty(old_quantity),
            "new": format_qty(quantity),
            "label": "Кількість",
        }
    if date != old_date:
        changes["date"] = {
            "old": old_date.strftime("%d.%m.%Y"),
            "new": date.strftime("%d.%m.%Y"),
            "label": "Дата операції",
        }
    if price is not None and price != current.price:
        if not has_own_price(current):
            raise InvalidPriceError("Ціну цієї операції тут не змінюють.")
        changes["price"] = {
            "old": f"{current.price:.2f}",
            "new": f"{price:.2f}",
            "label": "Ціна",
        }
        current.price = price
    if not changes:
        return changes

    txns = [current]
    if current.transfer_group_id:
        txns.append(_transfer_pair(current, related))

    before = _balance_delta(txns, -1)
    for t in txns:
        t.quantity = quantity
        t.date = date
    after = _balance_delta(txns, +1)
    _check_balance_after({key: before[key] + after[key] for key in before})
    for t in txns:
        t.save(update_fields=["quantity", "date", "price"])
    _refresh_avg_prices(txns)

    if "quantity" in changes:
        note = f"✏️ Прийом виправлено: {{rows}} (було {changes['quantity']['old']})."
        if reason:
            # Дужки в тексті користувача не мають зламати форматування
            note += " Причина: " + reason.replace("{", "{{").replace("}", "}}")
        _sync_order_with_receipts(txns, user, note)
    return changes


@transaction.atomic
def soft_delete_transaction(txn, user=None):
    """
    Переносить транзакцію в кошик. Переміщення переноситься цілком (обидві половини),
    а прихід, який уже витрачено, видалити не можна: залишок став би від'ємним.
    Прихід по заявці знімається і з неї, тож товар можна прийняти знову.
    Повертає список перенесених транзакцій.
    """
    txns = _lock_related(txn, Transaction.objects)
    _check_balance_after(_balance_delta(txns, -1))
    for t in txns:
        t.delete()
    _refresh_avg_prices(txns)
    _sync_order_with_receipts(txns, user, "🗑️ Прийом скасовано: {rows}.")
    return txns


@transaction.atomic
def restore_transaction(txn, user=None):
    """
    Повертає транзакцію з кошика (переміщення — цілком). Списання не повертається,
    якщо на складі вже немає стільки товару. Прихід по заявці знову рахується в ній.
    """
    related = _lock_related(txn, Transaction.all_objects)
    _check_transfer_is_whole(related)
    txns = [t for t in related if t.is_deleted]
    _check_balance_after(_balance_delta(txns, +1))
    for t in txns:
        t.restore()
    _refresh_avg_prices(txns)
    _sync_order_with_receipts(txns, user, "↩️ Прийом повернуто з кошика: {rows}.")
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
