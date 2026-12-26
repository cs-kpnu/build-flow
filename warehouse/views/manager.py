from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, When
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages

# --- Models Import ---
from ..models import Order, OrderComment, Supplier, SupplierPrice
from ..services import inventory, purchasing
from .utils import (
    log_audit,
    notify_comment,
    get_allowed_warehouses,
    enforce_warehouse_access_or_404,
)
from ..decorators import staff_required

# --- Forms Import ---
from ..forms import OrderCommentForm


@staff_required
def dashboard(request):
    """
    Головна панель менеджера (Dashboard).
    Фільтрує дані за дозволеними складами.
    """
    # Отримуємо дозволені склади для користувача
    allowed_warehouses = get_allowed_warehouses(request.user)

    # Базовий QuerySet заявок з фільтрацією по дозволених складах
    base_orders = Order.objects.filter(warehouse__in=allowed_warehouses)

    # KPI Статистика (один запит замість п'яти)
    orders_stat = base_orders.aggregate(
        new=Count("id", filter=Q(status="new")),
        approved=Count("id", filter=Q(status="approved")),
        purchasing=Count("id", filter=Q(status="purchasing")),
        transit=Count("id", filter=Q(status="transit")),
        active_total=Count(
            "id", filter=~Q(status__in=["completed", "rejected", "draft"])
        ),
    )

    # Фільтрація списку останніх заявок
    # Спершу нові заявки, з них термінові: саме вони чекають на менеджера
    recent_orders = (
        base_orders.select_related("warehouse", "created_by")
        .prefetch_related("items__material")
        .annotate(
            waits=Case(
                When(status="new", priority="critical", then=0),
                When(status="new", priority="high", then=1),
                When(status="new", then=2),
                default=3,
                output_field=IntegerField(),
            )
        )
        .order_by("waits", "-created_at")
    )

    status = request.GET.get("status")
    if status:
        recent_orders = recent_orders.filter(status=status)

    # Ліміт 10 для дашборду
    recent_orders = recent_orders[:10]

    low_stock = inventory.low_stock_materials()

    context = {
        "stats": orders_stat,
        "recent_orders": recent_orders,
        "low_stock_materials": low_stock[:5],
        "low_stock_count": low_stock.count(),
        "unpriced_orders": purchasing.receipts_without_price()
        .filter(warehouse__in=allowed_warehouses)
        .values("order")
        .distinct()
        .count(),
        "page_title": "Панель керування",
        "current_status": status,
    }
    return render(request, "warehouse/manager_dashboard.html", context)


@staff_required
def order_detail(request, pk):
    """
    Детальний перегляд заявки: інформація, позиції, коментарі (чат).
    Перевіряє доступ до складу заявки.
    """
    order = get_object_or_404(
        Order.objects.select_related("warehouse", "created_by", "source_warehouse"),
        pk=pk,
    )

    # Перевірка доступу до складу заявки
    enforce_warehouse_access_or_404(request.user, order.warehouse)

    if request.method == "POST" and "add_comment" in request.POST:
        comment_form = OrderCommentForm(request.POST)
        if comment_form.is_valid():
            comment = comment_form.save(commit=False)
            comment.order = order
            comment.author = request.user
            comment.save()
            notify_comment(request, comment)
            messages.success(request, "Коментар додано!")
            return redirect("manager_order_detail", pk=pk)
        else:
            messages.error(request, "Помилка: перевірте текст коментаря.")
    else:
        comment_form = OrderCommentForm()

    return _render_order_detail(request, order, comment_form)


def _render_order_detail(request, order, comment_form=None, entered=None):
    """entered: введені, але не збережені ціни (після помилки їх не треба набирати знову)."""
    items = list(
        order.items.select_related("material", "supplier").order_by("pk").all()
    )
    prices_editable = bool(items) and purchasing.can_edit_prices(order)
    context = {
        "order": order,
        "items": items,
        "prices_editable": prices_editable,
        "price_rows": _price_rows(items, entered) if prices_editable else [],
        "has_unpriced_receipt": purchasing.receipts_without_price()
        .filter(order=order)
        .exists(),
        "can_split": purchasing.can_split(order) and len(items) > 1,
        "comments": order.comments.select_related("author").order_by("created_at"),
        "comment_form": comment_form or OrderCommentForm(),
        "page_title": f"Заявка #{order.id}",
    }
    return render(request, "warehouse/order_detail.html", context)


# ==============================================================================
# ЦІНИ ТА ПОСТАЧАЛЬНИКИ
# ==============================================================================

NEW_SUPPLIER_PREFIX = "new:"


def _supplier_options(items):
    """
    Постачальники для кожної позиції: спершу ті, в чиєму прайсі є цей матеріал
    (від найдешевшого), потім решта.
    """
    suppliers = list(Supplier.objects.order_by("name"))
    prices_by_material = {}
    for sp in (
        SupplierPrice.objects.filter(
            material_id__in={item.material_id for item in items}
        )
        .select_related("supplier")
        .order_by("price")
    ):
        prices_by_material.setdefault(sp.material_id, []).append(sp)

    options = []
    for item in items:
        priced = prices_by_material.get(item.material_id, [])
        priced_ids = {sp.supplier_id for sp in priced}
        options.append(
            {
                "item": item,
                "priced": priced,
                "others": [s for s in suppliers if s.pk not in priced_ids],
            }
        )
    return options


def _price_rows(items, entered=None):
    rows = _supplier_options(items)
    for row in rows:
        item = row["item"]
        if entered:
            supplier, price = entered.get(item.pk, ("", ""))
        else:
            supplier = str(item.supplier_id or "")
            price = (
                ""
                if item.supplier_price is None
                else f"{item.supplier_price:.2f}".replace(".", ",")
            )
        row["supplier_value"] = supplier
        row["price_value"] = price
        if supplier.startswith(NEW_SUPPLIER_PREFIX):
            row["new_supplier"] = supplier.removeprefix(NEW_SUPPLIER_PREFIX)
    return rows


def _parse_price(raw, material):
    """Порожнє поле означає, що ціни ще не знають."""
    raw = "".join(raw.split()).replace(",", ".")
    if not raw:
        return None
    try:
        price = Decimal(raw)
    except InvalidOperation:
        price = None
    if price is None or not price.is_finite() or not 0 < price < Decimal("1e12"):
        raise purchasing.PurchaseError(
            f"{material.name}: ціна має бути числом, більшим за нуль. "
            "Якщо ціни ще немає, залиште поле порожнім."
        )
    price = price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not price:
        raise purchasing.PurchaseError(f"{material.name}: ціна менша за копійку.")
    return price


def _parse_supplier(raw, material):
    """Значення зі списку: порожньо, номер постачальника або «new:Назва» для нового."""
    raw = raw.strip()
    if not raw:
        return None
    if raw.startswith(NEW_SUPPLIER_PREFIX):
        name = " ".join(raw.removeprefix(NEW_SUPPLIER_PREFIX).split())
        if not name or len(name) > 100:
            raise purchasing.PurchaseError(
                f"{material.name}: назва постачальника має бути до 100 символів."
            )
        return Supplier.objects.filter(
            name__iexact=name
        ).first() or Supplier.objects.create(name=name)
    supplier = Supplier.objects.filter(pk=raw).first() if raw.isdecimal() else None
    if supplier is None:
        raise purchasing.PurchaseError(
            f"{material.name}: такого постачальника вже немає, виберіть іншого."
        )
    return supplier


@staff_required
def order_prices(request, pk):
    """Зберігає постачальників і ціни позицій заявки. Форма — на сторінці заявки."""
    if request.method != "POST":
        return redirect("manager_order_detail", pk=pk)

    order = get_object_or_404(
        Order.objects.select_related("warehouse", "created_by", "source_warehouse"),
        pk=pk,
    )
    enforce_warehouse_access_or_404(request.user, order.warehouse)

    # Беремо лише позиції цієї заявки (захист від IDOR)
    entered = {}
    for item in order.items.select_related("material"):
        if f"price_{item.pk}" in request.POST:
            entered[item.pk] = (
                request.POST.get(f"supplier_{item.pk}", ""),
                request.POST[f"price_{item.pk}"],
            )

    try:
        with transaction.atomic():
            materials = {i.pk: i.material for i in order.items.all()}
            changes, repriced = purchasing.save_order_prices(
                order,
                {
                    item_pk: (
                        _parse_supplier(supplier, materials[item_pk]),
                        _parse_price(price, materials[item_pk]),
                    )
                    for item_pk, (supplier, price) in entered.items()
                },
                remember=bool(request.POST.get("remember_prices")),
            )
    except purchasing.PurchaseError as e:
        messages.error(request, str(e))
        return _render_order_detail(request, order, entered=entered)

    if changes or repriced:
        log_audit(
            request,
            "UPDATE",
            order,
            new_val=f"Ціни закупівлі. Приходів з оновленою ціною: {repriced}",
            changed_fields=changes or None,
        )
    if repriced:
        messages.success(
            request, "Ціни збережено. Прийнятий по цій заявці товар теж отримав ціну."
        )
    else:
        messages.success(request, "Ціни збережено.")
    return redirect("manager_order_detail", pk=pk)


@staff_required
def order_approve(request, pk):
    """
    Погодження заявки.
    """
    order = get_object_or_404(Order.objects.select_related("warehouse"), pk=pk)
    enforce_warehouse_access_or_404(request.user, order.warehouse)

    if request.method == "POST":
        if order.status not in ("new", "rfq"):
            messages.error(
                request,
                f"Погодити можна лише нову заявку. Поточний статус: {order.get_status_display()}.",
            )
            return redirect("manager_order_detail", pk=pk)

        old_status = order.get_status_display()
        order.status = "approved"
        order._actor = request.user
        order.save()

        OrderComment.objects.create(
            order=order,
            author=request.user,
            text="✅ Заявку погоджено. Передано в закупівлю.",
        )
        log_audit(
            request,
            "ORDER_STATUS",
            order,
            changed_fields={
                "status": {
                    "old": old_status,
                    "new": order.get_status_display(),
                    "label": "Статус",
                }
            },
        )
        messages.success(request, f"Заявку #{order.id} погоджено!")
        return redirect("manager_order_detail", pk=pk)

    return render(
        request,
        "warehouse/order_confirm_action.html",
        {"order": order, "action": "approve", "title": "Погодити заявку?"},
    )


@staff_required
def order_reject(request, pk):
    """
    Відхилення заявки.
    """
    order = get_object_or_404(Order.objects.select_related("warehouse"), pk=pk)
    enforce_warehouse_access_or_404(request.user, order.warehouse)

    if request.method == "POST":
        if order.status in ("completed", "rejected"):
            messages.error(
                request,
                f"Заявку вже закрито ({order.get_status_display()}), відхилити її не можна.",
            )
            return redirect("manager_order_detail", pk=pk)

        # Частина товару вже на складі, тож «Відхилено» було б неправдою
        if order.items.filter(quantity_fact__gt=0).exists():
            messages.error(
                request,
                "Частину заявки вже прийнято на склад. Закрити її можна на сторінці прийому.",
            )
            return redirect("confirm_receipt", pk=pk)

        reason = request.POST.get("reason", "Без пояснення")
        old_status = order.get_status_display()
        order.status = "rejected"
        order._actor = request.user
        order.save()

        OrderComment.objects.create(
            order=order,
            author=request.user,
            text=f"🚫 Заявку відхилено. Причина: {reason}",
        )
        log_audit(
            request,
            "ORDER_STATUS",
            order,
            old_val=f"Причина: {reason}",
            changed_fields={
                "status": {
                    "old": old_status,
                    "new": order.get_status_display(),
                    "label": "Статус",
                }
            },
        )
        messages.warning(request, f"Заявку #{order.id} відхилено.")
        return redirect("manager_order_detail", pk=pk)

    return render(
        request,
        "warehouse/order_confirm_action.html",
        {"order": order, "action": "reject", "title": "Відхилити заявку?"},
    )


@staff_required
def order_to_purchasing(request, pk):
    """
    Передача погодженої заявки в закупівлю (approved → purchasing).
    """
    order = get_object_or_404(Order.objects.select_related("warehouse"), pk=pk)
    enforce_warehouse_access_or_404(request.user, order.warehouse)

    if request.method == "POST":
        if order.status != "approved":
            messages.error(
                request,
                "Заявку можна передати в закупівлю лише зі статусу 'Погоджено'.",
            )
            return redirect("manager_order_detail", pk=pk)

        old_status = order.get_status_display()
        order.status = "purchasing"
        order._actor = request.user
        order.save()

        OrderComment.objects.create(
            order=order, author=request.user, text="🛒 Заявку передано в закупівлю."
        )
        log_audit(
            request,
            "ORDER_STATUS",
            order,
            changed_fields={
                "status": {
                    "old": old_status,
                    "new": order.get_status_display(),
                    "label": "Статус",
                }
            },
        )
        messages.success(request, f"Заявку #{order.id} передано в закупівлю!")
        return redirect("manager_order_detail", pk=pk)

    return render(
        request,
        "warehouse/order_confirm_action.html",
        {"order": order, "action": "purchasing", "title": "Передати в закупівлю?"},
    )


# ==============================================================================
# SPLIT ORDER (РОЗДІЛЕННЯ ЗАЯВКИ)
# ==============================================================================


@staff_required
def split_order(request, pk):
    """Розділення заявки на кілька: по одній на кожного постачальника."""
    order = get_object_or_404(Order.objects.select_related("warehouse"), pk=pk)
    enforce_warehouse_access_or_404(request.user, order.warehouse)

    items = list(order.items.select_related("material", "supplier").order_by("pk"))

    if request.method == "POST":
        suppliers = {f"sup_{s.pk}": s for s in Supplier.objects.all()}
        choices = {
            item.pk: suppliers[request.POST[f"item_{item.pk}"]]
            for item in items
            if request.POST.get(f"item_{item.pk}") in suppliers
        }
        try:
            created = purchasing.split_order(order, choices, request.user)
        except purchasing.PurchaseError as e:
            messages.error(request, str(e))
            return redirect("manager_order_detail", pk=pk)

        if created:
            numbers = ", ".join(f"#{o.pk}" for o in created)
            log_audit(request, "UPDATE", order, new_val=f"Розділено, нові: {numbers}")
            messages.success(
                request,
                f"Заявку #{order.pk} розділено. Нові заявки: {numbers}.",
            )
        elif choices:
            log_audit(request, "UPDATE", order, new_val="Призначено постачальника")
            messages.success(
                request, "Постачальника записано. Ділити заявку не довелося."
            )
        else:
            messages.info(request, "Постачальників не вибрано, заявка не змінилася.")
        return redirect("manager_order_detail", pk=pk)

    if not purchasing.can_split(order):
        messages.warning(
            request,
            f"Заявку #{order.pk} не можна розділити: {order.get_status_display()}.",
        )
        return redirect("manager_order_detail", pk=pk)

    return render(
        request,
        "warehouse/split_order.html",
        {"order": order, "items_with_suppliers": _supplier_options(items)},
    )


# ==============================================================================
# COMPATIBILITY LAYER (ALIASES & STUBS)
# ==============================================================================

# Aliases
manager_dashboard = dashboard
manager_order_detail = order_detail


@staff_required
def manager_process_order(request, pk):
    """
    Редирект на деталі заявки, оскільки процес погодження змінено.
    Відображає шаблон-повідомлення.
    """
    order = get_object_or_404(Order.objects.select_related("warehouse"), pk=pk)
    enforce_warehouse_access_or_404(request.user, order.warehouse)
    return render(request, "warehouse/manager_process_order.html", {"order": order})
