from django.db import transaction
from django.db.models import Q, Count
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages

# --- Models Import ---
from ..models import Order, OrderComment, Material, Supplier, SupplierPrice
from .utils import (
    log_audit,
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
    recent_orders = (
        base_orders.select_related("warehouse", "created_by")
        .prefetch_related("items__material")
        .order_by("-created_at")
    )

    status = request.GET.get("status")
    if status:
        recent_orders = recent_orders.filter(status=status)

    # Ліміт 10 для дашборду
    recent_orders = recent_orders[:10]

    # Матеріали з низьким запасом (тільки по дозволених складах)
    low_stock_materials = (
        Material.objects.filter(
            min_limit__gt=0, transactions__warehouse__in=allowed_warehouses
        )
        .distinct()
        .order_by("-min_limit")[:5]
    )

    context = {
        "stats": orders_stat,
        "recent_orders": recent_orders,
        "low_stock_materials": low_stock_materials,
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
            messages.success(request, "Коментар додано!")
            return redirect("manager_order_detail", pk=pk)
        else:
            messages.error(request, "Помилка: перевірте текст коментаря.")
    else:
        comment_form = OrderCommentForm()

    context = {
        "order": order,
        # Використовуємо items.all() - канонічний спосіб
        "items": order.items.select_related("material").all(),
        "comments": order.comments.select_related("author").order_by("created_at"),
        "comment_form": comment_form,
        "page_title": f"Заявка #{order.id}",
    }
    return render(request, "warehouse/order_detail.html", context)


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
    """
    Розділення заявки на декілька частин (наприклад, різні постачальники).
    Працює з items, а не з legacy material field.
    """
    original_order = get_object_or_404(Order.objects.select_related("warehouse"), pk=pk)
    enforce_warehouse_access_or_404(request.user, original_order.warehouse)
    items = original_order.items.select_related("material").all()

    # Групуємо постачальників для форми
    suppliers = Supplier.objects.all()
    suppliers_map = {s.id: s for s in suppliers}

    if request.method == "POST":
        with transaction.atomic():
            # Ре-фетч із блокуванням щоб уникнути паралельного split тієї ж заявки
            original_order = Order.objects.select_for_update().get(pk=pk)
            items = original_order.items.select_related("material").all()

            new_orders_map = {}
            moved_count = 0

            for item in items:
                group_key = request.POST.get(f"item_{item.id}")

                # Якщо група не 'default'/'original' (залишити в старій), переносимо
                if group_key and group_key != "original":
                    if group_key not in new_orders_map:
                        supplier_id = None
                        supplier = None

                        if group_key.startswith("sup_"):
                            try:
                                supplier_id = int(group_key.split("_")[1])
                                supplier = Supplier.objects.get(pk=supplier_id)
                            except (ValueError, Supplier.DoesNotExist):
                                pass

                        new_order = Order.objects.create(
                            warehouse=original_order.warehouse,
                            created_by=original_order.created_by,
                            status="new",
                            priority=original_order.priority,
                            expected_date=original_order.expected_date,
                            supplier=supplier,
                            note=f"Розділено із заявки #{original_order.id}",
                        )
                        new_orders_map[group_key] = new_order

                    target_order = new_orders_map[group_key]
                    item.order = target_order

                    # Підтягуємо ціну постачальника
                    if target_order.supplier:
                        price_obj = SupplierPrice.objects.filter(
                            supplier=target_order.supplier, material=item.material
                        ).first()
                        if price_obj:
                            item.supplier_price = price_obj.price

                    item.save()
                    moved_count += 1

            if new_orders_map:
                original_order.note = f"{original_order.note} | Частково розділена."
                original_order.save()

                if original_order.items.count() == 0:
                    original_order.status = "rejected"
                    original_order._actor = request.user
                    original_order.note += " (Всі товари перенесено)"
                    original_order.save()

                log_audit(
                    request,
                    "UPDATE",
                    original_order,
                    new_val=f"Split into {len(new_orders_map)} new orders",
                )
                messages.success(
                    request,
                    f"Успішно розділено на {len(new_orders_map)} нових заявок! Перенесено {moved_count} товарів.",
                )

            return redirect("manager_dashboard")

    # Для кожного item готуємо: постачальники з ціною та без
    items_with_suppliers = []
    # Ціни постачальників для всіх позицій одним запитом
    prices_by_material = {}
    for sp in (
        SupplierPrice.objects.filter(
            material_id__in={item.material_id for item in items}
        )
        .select_related("supplier")
        .order_by("price")
    ):
        prices_by_material.setdefault(sp.material_id, []).append(sp)

    for item in items:
        prices = prices_by_material.get(item.material_id, [])
        priced_ids = {sp.supplier_id for sp in prices}
        other_suppliers = [
            s for sid, s in suppliers_map.items() if sid not in priced_ids
        ]
        items_with_suppliers.append(
            {
                "item": item,
                "priced": prices,  # постачальники з ціною
                "others": other_suppliers,  # постачальники без ціни
            }
        )

    return render(
        request,
        "warehouse/split_order.html",
        {
            "order": original_order,
            "items_with_suppliers": items_with_suppliers,
        },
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
