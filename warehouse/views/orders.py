from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
import datetime
from decimal import Decimal, InvalidOperation
from django.http import HttpResponse
import logging

logger = logging.getLogger("warehouse")

from ..models import Order, Transaction
from ..forms import (
    EMPTY_ORDER_ERROR,
    OrderForm,
    OrderItemFormSet,
    order_is_empty,
    validate_image_file,
)
from ..services import inventory, notifications, purchasing
from ..services.inventory import InsufficientStockError
from ..services.excel_utils import create_excel_response
from .utils import (
    log_audit,
    notify_safely,
    check_access,
    capture_order_snapshot,
    compute_order_diff,
    restrict_warehouses_qs,
)
from ..decorators import staff_required, logistics_access_required
from ..roles import can_ship

# ==============================================================================
# СПИСОК ЗАЯВОК (ORDER LIST)
# ==============================================================================


def _parse_date(value):
    """Безпечно парсить дату з GET-параметра. Повертає None при помилці."""
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        return None


@login_required
def order_list(request):
    """
    Загальний список заявок з фільтрацією.
    Відображає всі заявки, відсортовані від найновіших.
    """
    # Оптимізація: завантажуємо пов'язані об'єкти (склад, автор) та товари (items + матеріали)
    orders = (
        Order.objects.select_related("warehouse", "created_by", "source_warehouse")
        .prefetch_related("items__material")
        .order_by("-created_at")
    )
    # Не-staff бачить лише заявки своїх складів (як в інших списках)
    orders = restrict_warehouses_qs(orders, request.user)

    # Фільтрація по статусу
    status = request.GET.get("status")
    if status:
        orders = orders.filter(status=status)

    # Прийняті по 0 грн: менеджеру треба вписати ціну
    no_price = request.user.is_staff and request.GET.get("no_price") == "1"
    if no_price:
        orders = orders.filter(
            pk__in=purchasing.receipts_without_price().values("order")
        )

    # Фільтрація по датах
    # Некоректна дата в GET більше не дає 500, а просто ігнорується
    date_from = _parse_date(request.GET.get("date_from"))
    date_to = _parse_date(request.GET.get("date_to"))
    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)

    # EXPORT TO EXCEL
    if request.GET.get("export") == "excel":
        headers = [
            "ID",
            "Дата",
            "Тип",
            "Об'єкт",
            "Статус",
            "Пріоритет",
            "Автор",
            "Позицій",
            "Сума (грн)",
        ]
        rows = []
        for order in orders:
            order_type = "Переміщення" if order.source_warehouse else "Закупівля"
            total_sum = sum(
                item.quantity
                * (
                    item.material.current_avg_price or 0
                    if item.supplier_price is None or order.source_warehouse
                    else item.supplier_price
                )
                for item in order.items.all()
            )
            rows.append(
                [
                    order.id,
                    order.created_at.strftime("%d.%m.%Y"),
                    order_type,
                    order.warehouse.name,
                    order.get_status_display(),
                    order.get_priority_display(),
                    order.created_by.get_full_name() if order.created_by else "—",
                    len(order.items.all()),
                    float(total_sum),
                ]
            )
        filename = f"Orders_{timezone.now().strftime('%Y-%m-%d')}.xlsx"
        return create_excel_response(
            headers, rows, filename, sheet_title="Журнал заявок"
        )

    return render(
        request,
        "warehouse/order_list.html",
        {
            "orders": orders,
            "f_status": status,
            "f_no_price": no_price,
            "f_date_from": date_from,
            "f_date_to": date_to,
        },
    )


# ==============================================================================
# СТВОРЕННЯ ТА РЕДАГУВАННЯ (CREATE / EDIT)
# ==============================================================================


@login_required
def create_order(request):
    """
    Створення нової заявки.
    """
    if request.method == "POST":
        form = OrderForm(request.POST, request.FILES, user=request.user)
        formset = OrderItemFormSet(request.POST)

        valid = form.is_valid() and formset.is_valid()
        if valid and order_is_empty(form, formset):
            form.add_error(None, EMPTY_ORDER_ERROR)
            valid = False

        if valid:
            try:
                with transaction.atomic():
                    order = form.save(commit=False)
                    order.created_by = request.user
                    order.save()

                    formset.instance = order
                    formset.save()

                    log_audit(request, "CREATE", order, new_val="Створено заявку")
                    notify_safely(
                        notifications.notify_new_order,
                        order,
                        request.build_absolute_uri(
                            reverse("manager_order_detail", args=[order.pk])
                        ),
                    )
                    messages.success(request, f"Заявку #{order.id} успішно створено!")

                    if request.user.is_staff:
                        return redirect("manager_order_detail", pk=order.id)
                    else:
                        return redirect("foreman_order_detail", pk=order.id)
            except (ValidationError, ValueError) as e:
                messages.error(request, f"Помилка валідації: {e}")
            except Exception:
                logger.exception(f"Order creation failed for user {request.user.id}")
                messages.error(
                    request, "Помилка при створенні заявки. Спробуйте ще раз."
                )
    else:
        form = OrderForm(
            user=request.user,
            initial={"warehouse": request.session.get("active_warehouse_id")},
        )
        formset = OrderItemFormSet()

    return render(
        request,
        "warehouse/create_order.html",
        {"form": form, "formset": formset, "edit_mode": False},
    )


@login_required
@transaction.atomic
def edit_order(request, pk):
    """
    Редагування існуючої заявки.
    """
    # Блокуємо заявку: прийом, проведений у цю ж мить, не має загубитися
    orders = Order.objects.all()
    if request.method == "POST":
        orders = orders.select_for_update()
    order = get_object_or_404(orders, pk=pk)

    # Перевірка прав: редагувати може автор або менеджер
    if not request.user.is_staff and order.created_by != request.user:
        return HttpResponse("⛔ Немає доступу до редагування цієї заявки", status=403)

    # Заборона редагування завершених заявок (опціонально)
    if order.status in ["completed", "rejected"]:
        messages.warning(
            request, "Цю заявку вже не можна редагувати, оскільки вона закрита."
        )
        # Редірект на перегляд
        if request.user.is_staff:
            return redirect("manager_order_detail", pk=order.id)
        else:
            return redirect("foreman_order_detail", pk=order.id)

    # Прораб (не staff) може редагувати лише нову заявку: після погодження
    # менеджером кількості та позиції змінює тільки менеджер.
    if not request.user.is_staff and order.status != "new":
        messages.warning(
            request,
            "Редагувати можна лише нову заявку. Після погодження зміни вносить менеджер.",
        )
        return redirect("foreman_order_detail", pk=order.id)

    if request.method == "POST":
        form = OrderForm(request.POST, request.FILES, instance=order, user=request.user)
        formset = OrderItemFormSet(request.POST, instance=order)

        valid = form.is_valid() and formset.is_valid()
        if valid and order_is_empty(form, formset):
            form.add_error(None, EMPTY_ORDER_ERROR)
            valid = False

        if valid:
            try:
                with transaction.atomic():
                    old_snapshot = capture_order_snapshot(order)
                    form.save()
                    formset.save()
                    inventory.close_if_fully_received(order, request.user)
                    changed = compute_order_diff(old_snapshot, order)

                    log_audit(
                        request,
                        "UPDATE",
                        order,
                        new_val="Редаговано заявку",
                        changed_fields=changed or None,
                    )
                    messages.success(request, f"Заявку #{order.id} успішно оновлено!")

                    if request.user.is_staff:
                        return redirect("manager_order_detail", pk=order.id)
                    else:
                        return redirect("foreman_order_detail", pk=order.id)
            except (ValidationError, ValueError) as e:
                messages.error(request, f"Помилка валідації: {e}")
            except Exception:
                logger.exception(
                    f"Order edit failed for order {order.id}, user {request.user.id}"
                )
                messages.error(request, "Помилка при збереженні. Спробуйте ще раз.")
    else:
        form = OrderForm(instance=order, user=request.user)
        formset = OrderItemFormSet(instance=order)

    return render(
        request,
        "warehouse/create_order.html",
        {"form": form, "formset": formset, "edit_mode": True},
    )


@login_required
@require_POST
def delete_order(request, pk):
    """
    М'яке видалення заявки (переміщення до кошика).
    """
    order = get_object_or_404(Order, pk=pk)

    if not request.user.is_staff and order.created_by != request.user:
        return HttpResponse("⛔ Немає доступу", status=403)

    if order.status not in ("new", "rejected"):
        messages.error(
            request, "До кошика можна перемістити лише нову або відхилену заявку."
        )
    else:
        log_audit(request, "DELETE", order, old_val=f"Order #{order.id} moved to trash")
        order.delete()  # soft delete
        messages.success(request, f"Заявку #{order.id} переміщено до кошика.")

    if request.user.is_staff:
        return redirect("manager_dashboard")
    return redirect("index")


# ==============================================================================
# ЛОГІСТИКА
# ==============================================================================


@logistics_access_required
def logistics_monitor(request):
    """
    Монітор логіста: заявки в статусі 'purchasing' (треба везти) та 'transit' (їдуть).
    """
    purchasing_orders = (
        Order.objects.filter(status="purchasing")
        .select_related("warehouse", "created_by")
        .prefetch_related("items__material", "items__supplier")
        .order_by("expected_date")
    )
    transit_orders = (
        Order.objects.filter(status="transit")
        .select_related("warehouse", "created_by")
        .prefetch_related("items__material", "items__supplier")
        .order_by("expected_date")
    )

    return render(
        request,
        "warehouse/logistics.html",
        {"purchasing_orders": purchasing_orders, "transit_orders": transit_orders},
    )


@logistics_access_required
def mark_order_shipped(request, pk):
    """
    Логіст позначає, що товар виїхав (status -> transit).
    """
    order = get_object_or_404(Order, pk=pk)

    if request.method == "POST":
        # Відправити можна лише заявку в закупівлі. Інакше, наприклад, вже
        # прийняту заявку можна було б повернути в 'transit' і прийняти вдруге.
        if order.status != "purchasing":
            messages.error(
                request,
                f"Заявку #{order.id} не можна відправити — статус: {order.get_status_display()}.",
            )
            return redirect("logistics_monitor")

        # Телефон водія й номер авто дописуємо в примітку, її бачить прораб
        details = [
            f"{label}: {value}"
            for label, value in (
                ("телефон водія", request.POST.get("driver_phone", "").strip()),
                ("авто", request.POST.get("vehicle_number", "").strip()),
            )
            if value
        ]
        if details:
            order.note = f"{order.note}\n[Логістика] {', '.join(details)}".strip()

        old_status = order.get_status_display()
        order.status = "transit"
        order._actor = request.user
        order.save()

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
        messages.success(request, f"Заявку #{order.id} відправлено (Transit).")

    return redirect("logistics_monitor")


def _parse_receipt_quantities(order, post):
    """
    Читає кількості з форми прийому: {item_id: Decimal}.
    Порожнє поле означає, що позицію цього разу не привезли. Незрозуміле або
    від'ємне число — помилка: інакше позиція мовчки не потрапила б на склад.
    """
    quantities = {}
    # Беремо лише позиції цієї заявки (захист від IDOR)
    for item in order.items.all():
        raw = post.get(f"item_qty_{item.pk}", "").strip()
        if not raw:
            continue
        try:
            qty = Decimal(raw.replace(" ", "").replace(",", "."))
        except InvalidOperation:
            qty = None
        if qty is None or not qty.is_finite() or qty < 0:
            raise ValidationError(f"Некоректна кількість: {item.material.name}.")
        quantities[item.pk] = qty
    return quantities


def _excess_items(order, quantities):
    """Позиції, яких приймають більше, ніж лишилося привезти."""
    return [
        item
        for item in order.items.all()
        if quantities.get(item.pk, 0) > item.quantity_remaining
    ]


def _parse_receipt_state(post):
    """Скільки було прийнято, коли відкрили форму (захист від повторного прийому)."""
    try:
        return Decimal(post["received_before"])
    except (KeyError, InvalidOperation):
        return None


@login_required
def confirm_receipt(request, pk):
    """
    Підтвердження отримання (на складі).
    GET  — показує форму прийому (confirm_receipt.html).
    POST — викликає сервіс inventory.process_order_receipt і редіректить.
           З прапорцем refuse_delivery товар не зараховується.
    """
    order = get_object_or_404(
        Order.objects.select_related("warehouse", "source_warehouse").prefetch_related(
            "items__material"
        ),
        pk=pk,
    )

    # Перевірка доступу до складу
    if not check_access(request.user, order.warehouse):
        return HttpResponse("Немає доступу до складу цієї заявки", status=403)

    # Прийом можливий лише коли товар в дорозі або ще не відправлений (purchasing)
    if order.status not in ("transit", "purchasing", "approved"):
        messages.warning(
            request,
            f"Заявку #{order.id} не можна прийняти — статус: {order.get_status_display()}.",
        )
        if request.user.is_staff:
            return redirect("manager_order_detail", pk=order.id)
        return redirect("foreman_order_detail", pk=order.id)

    if request.method == "POST":
        proof_photo = request.FILES.get("proof_photo")
        comment = request.POST.get("comment", "")
        waybill_number = request.POST.get("waybill_number", "").strip()

        max_length = Transaction._meta.get_field("waybill_number").max_length
        if len(waybill_number) > max_length:
            messages.error(
                request, f"Номер ТТН задовгий: можна до {max_length} символів."
            )
            return _render_receipt_form(request, order)

        # Фото ТТН перевіряємо так само, як у формах: розмір, розширення і що це справді зображення.
        # Без цього через прийом можна було завантажити довільний файл (наприклад .html) у media.
        if proof_photo:
            try:
                validate_image_file(proof_photo)
            except ValidationError as e:
                messages.error(request, f"Фото не прийнято: {' '.join(e.messages)}")
                return _render_receipt_form(request, order)

        try:
            expected = _parse_receipt_state(request.POST)
            if request.POST.get("refuse_delivery"):
                inventory.refuse_order_delivery(
                    order,
                    request.user,
                    proof_photo,
                    comment,
                    expected,
                    waybill_number=waybill_number,
                )
                order.refresh_from_db()
                log_audit(
                    request,
                    "ORDER_STATUS",
                    order,
                    new_val=f"Відмова від поставки: {order.get_status_display()}",
                )
                messages.warning(
                    request,
                    f"Поставку по заявці #{order.id} повернуто. На склад нічого не зараховано.",
                )
            else:
                quantities = _parse_receipt_quantities(order, request.POST)
                excess = _excess_items(order, quantities)
                if excess and not request.POST.get("confirm_excess"):
                    names = ", ".join(item.material.name for item in excess)
                    raise ValidationError(
                        f"Більше, ніж замовлено: {names}. Перевірте кількість і "
                        "підтвердьте, що привезли саме стільки."
                    )
                inventory.process_order_receipt(
                    order,
                    quantities,
                    request.user,
                    proof_photo,
                    comment,
                    close_order=bool(request.POST.get("close_order")),
                    expected_received=expected,
                    waybill_number=waybill_number,
                )
                order.refresh_from_db()
                log_audit(
                    request, "ORDER_RECEIVED", order, new_val="Items added to stock"
                )
                if order.status == "completed":
                    messages.success(
                        request, f"Заявку #{order.id} успішно прийнято на склад!"
                    )
                else:
                    messages.success(
                        request,
                        f"Частину заявки #{order.id} прийнято на склад. "
                        "Заявка чекає на решту.",
                    )
            if request.user.is_staff:
                return redirect("manager_order_detail", pk=order.id)
            return redirect("foreman_order_detail", pk=order.id)

        except InsufficientStockError as e:
            messages.error(request, f"Недостатньо товару на складі: {e.material.name}")
        except inventory.StaleReceiptError as e:
            messages.warning(request, str(e))
            return redirect("confirm_receipt", pk=order.id)
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        except ValueError as e:
            messages.error(request, str(e))
        except Exception:
            logger.exception(
                f"Order receipt failed for order {order.id}, user {request.user.id}"
            )
            messages.error(request, "Помилка при прийомі товару. Спробуйте ще раз.")

    # GET або POST з помилкою — показуємо форму
    return _render_receipt_form(request, order)


def _render_receipt_form(request, order):
    """Форма прийому. Після помилки повертає введене, щоб не набирати знову."""
    post = request.POST
    rows = []
    for item in order.items.all():
        value = post.get(f"item_qty_{item.pk}")
        if value is None:
            value = str(item.quantity_remaining)
        rows.append({"item": item, "value": value.replace(",", ".")})
    received = inventory.receipt_state(order)
    return render(
        request,
        "warehouse/confirm_receipt.html",
        {
            "order": order,
            "rows": rows,
            "received_before": str(received),
            "partly_received": received > 0,
            "comment": post.get("comment", ""),
            "waybill_number": post.get("waybill_number", ""),
            "close_order": bool(post.get("close_order")),
            "refuse_delivery": bool(post.get("refuse_delivery")),
        },
    )


# ==============================================================================
# AJAX & UTILS
# ==============================================================================


@login_required
def print_order_pdf(request, pk):
    """
    Генерація сторінки для друку заявки.
    """
    order = get_object_or_404(
        Order.objects.select_related("warehouse", "created_by").prefetch_related(
            "items__material", "items__supplier"
        ),
        pk=pk,
    )
    # Перевірка доступу
    # Друк: менеджер, логіст (для відправки) або користувач складу заявки
    if not can_ship(request.user) and not check_access(request.user, order.warehouse):
        return HttpResponse("⛔ Немає доступу", status=403)

    return render(request, "warehouse/print_order.html", {"order": order})


@login_required
def print_order_qr_labels(request, pk):
    """
    Сторінка друку QR-етикеток для матеріалів заявки.
    QR-код кодує 'MAT:{material.pk}' для сканування при прийомі товару.
    """
    order = get_object_or_404(Order, pk=pk)
    # Друк: менеджер, логіст (для відправки) або користувач складу заявки
    if not can_ship(request.user) and not check_access(request.user, order.warehouse):
        return HttpResponse("⛔ Немає доступу", status=403)
    items = order.items.select_related("material").all()
    return render(
        request,
        "warehouse/print_order_qr_labels.html",
        {
            "order": order,
            "items": items,
        },
    )


# ==============================================================================
# КОШИК (SOFT-DELETE TRASH)
# ==============================================================================


@staff_required
def trash_view(request):
    """
    Кошик: відображає м'яко видалені заявки та транзакції.
    Доступний тільки для персоналу (is_staff).
    """
    deleted_orders = (
        Order.all_objects.filter(is_deleted=True)
        .select_related("created_by", "warehouse")
        .order_by("-deleted_at")
    )
    deleted_transactions = (
        Transaction.all_objects.filter(is_deleted=True)
        .select_related("material", "warehouse", "created_by")
        .order_by("-deleted_at")
    )
    return render(
        request,
        "warehouse/trash.html",
        {
            "deleted_orders": deleted_orders,
            "deleted_transactions": deleted_transactions,
            "page_title": "Кошик",
        },
    )


@staff_required
@require_POST
def restore_order(request, pk):
    """Відновлення заявки з кошика."""
    order = Order.all_objects.filter(pk=pk, is_deleted=True).first()
    if not order:
        messages.error(request, "Заявку не знайдено в кошику.")
        return redirect("trash")
    order.restore()
    log_audit(
        request, "UPDATE", order, new_val=f"Order #{order.id} restored from trash"
    )
    messages.success(request, f"Заявку #{order.id} відновлено.")
    return redirect("trash")


@staff_required
def delete_order_permanent(request, pk):
    """Остаточне (фізичне) видалення заявки з кошика."""
    order = Order.all_objects.filter(pk=pk, is_deleted=True).first()
    if not order:
        messages.error(request, "Заявку не знайдено в кошику.")
        return redirect("trash")
    if request.method == "POST":
        order_id = order.id
        log_audit(
            request, "DELETE", order, old_val=f"Order #{order.id} permanently deleted"
        )
        order.hard_delete()
        messages.success(request, f"Заявку #{order_id} остаточно видалено.")
    return redirect("trash")


@staff_required
@require_POST
def delete_transaction(request, pk):
    """М'яке видалення транзакції (переміщення до кошика)."""
    txn = get_object_or_404(Transaction, pk=pk)
    try:
        moved = inventory.soft_delete_transaction(txn, request.user)
    except InsufficientStockError as e:
        messages.error(
            request,
            f"Транзакцію #{txn.id} не можна видалити: товар уже витрачено "
            f"(залишок {inventory.format_qty(e.available_qty)} {e.material.unit} на "
            f"«{e.warehouse.name}»). Спершу виправте списання або переміщення.",
        )
    else:
        ids = ", ".join(f"#{t.id}" for t in moved)
        log_audit(
            request, "DELETE", txn, old_val=f"Transaction(s) {ids} moved to trash"
        )
        messages.success(request, f"Транзакції {ids} переміщено до кошика.")
    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("index")


@staff_required
@require_POST
def restore_transaction(request, pk):
    """Відновлення транзакції з кошика."""
    txn = Transaction.all_objects.filter(pk=pk, is_deleted=True).first()
    if not txn:
        messages.error(request, "Транзакцію не знайдено в кошику.")
        return redirect("trash")
    try:
        restored = inventory.restore_transaction(txn, request.user)
    except InsufficientStockError as e:
        messages.error(
            request,
            f"Транзакцію #{txn.id} не можна відновити: на «{e.warehouse.name}» залишилось "
            f"лише {e.available_qty} {e.material.unit}.",
        )
        return redirect("trash")
    except inventory.BrokenTransferError as e:
        messages.error(request, f"Транзакцію #{txn.id} не можна відновити. {e}")
        return redirect("trash")
    ids = ", ".join(f"#{t.id}" for t in restored)
    log_audit(
        request, "UPDATE", txn, new_val=f"Transaction(s) {ids} restored from trash"
    )
    messages.success(request, f"Транзакції {ids} відновлено.")
    return redirect("trash")


@staff_required
def delete_transaction_permanent(request, pk):
    """Остаточне (фізичне) видалення транзакції з кошика."""
    txn = Transaction.all_objects.filter(pk=pk, is_deleted=True).first()
    if not txn:
        messages.error(request, "Транзакцію не знайдено в кошику.")
        return redirect("trash")
    if request.method == "POST":
        purged = inventory.purge_transaction(txn)
        ids = ", ".join(f"#{pk}" for pk in purged)
        log_audit(request, "DELETE", old_val=f"Transactions {ids} permanently deleted")
        messages.success(request, f"Остаточно видалено: {ids}.")
    return redirect("trash")
