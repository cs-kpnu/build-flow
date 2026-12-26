import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.db import transaction
from django.db.models import Sum, Q
from django.utils import timezone
from ..models import Transaction, Material, Order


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
            f"Insufficient stock: requested {requested_qty:.3f}, available {available_qty:.3f} "
            f"for material '{material.name}' on warehouse '{warehouse.name}'"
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


@transaction.atomic
def process_order_receipt(order, items_data, user, proof_photo=None, comment=""):
    """
    Прийом товарів по заявці.
    items_data: dict {item_id: quantity_fact}

    ВАЖЛИВО: Спочатку валідуємо ВСІ позиції, потім створюємо транзакції.
    Це запобігає частковому прийому при помилці валідації.
    """
    import logging

    logger = logging.getLogger("warehouse")

    # Блокуємо рядок заявки щоб уникнути дублювання при паралельних запитах
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status == "completed":
        raise ValueError(f"Заявку #{order.pk} вже прийнято.")

    transfer_group_id = None
    if order.source_warehouse:
        transfer_group_id = uuid.uuid4()

    # === ФАЗА 1: Валідація всіх позицій ===
    validated_items = []

    # select_related щоб уникнути N lazy-load запитів до material у циклі
    for item in order.items.select_related("material").all():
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
            assert_stock_available(order.source_warehouse, item.material, qty_dec)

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

    if not validated_items:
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

        # Накопичуємо зміни quantity_fact
        item.quantity_fact = qty_dec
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
    order.status = "completed"
    order._actor = user

    if proof_photo and hasattr(order, "proof_photo"):
        try:
            order.proof_photo = proof_photo
            order.save()
        except (IOError, OSError) as e:
            # Логуємо помилку збереження фото, але зберігаємо статус
            logger.warning(f"Failed to save proof_photo for order #{order.id}: {e}")
            order.save(update_fields=["status"])
    else:
        order.save(update_fields=["status"])

    return created_transactions


# ==============================================================================
# КОШИК: видалення та відновлення транзакцій без порушення залишків
# ==============================================================================


def _related_transactions(txn, manager):
    """Транзакція разом з парною половиною переміщення (якщо це переміщення)."""
    if txn.transfer_group_id:
        return list(manager.filter(transfer_group_id=txn.transfer_group_id))
    return [txn]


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
    Material.objects.select_for_update().get(pk=txn.material_id)
    txns = _related_transactions(txn, Transaction.objects)
    _check_balance_after(_balance_delta(txns, -1))
    for t in txns:
        t.delete()
    return txns


@transaction.atomic
def restore_transaction(txn):
    """
    Повертає транзакцію з кошика (переміщення — цілком). Списання не повертається,
    якщо на складі вже немає стільки товару.
    """
    Material.objects.select_for_update().get(pk=txn.material_id)
    txns = [
        t for t in _related_transactions(txn, Transaction.all_objects) if t.is_deleted
    ]
    _check_balance_after(_balance_delta(txns, +1))
    for t in txns:
        t.restore()
    return txns
