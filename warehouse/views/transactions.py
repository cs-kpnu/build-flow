from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django import forms
from decimal import Decimal, ROUND_HALF_UP
import logging

logger = logging.getLogger("warehouse")

from ..models import Transaction, Warehouse, Material
from ..decorators import staff_required
from ..forms import (
    TransactionCorrectionForm,
    TransactionForm,
    validate_operation_date,
)
from .utils import (
    get_warehouse_balance,
    log_audit,
    get_stock_json,
    enforce_warehouse_access_or_404,
    get_allowed_warehouses,
    parse_date_param,
    requested_id,
)
from ..roles import can_view_reports
from ..services import inventory

# Імпортуємо виняток для обробки помилок залишків
from ..services.inventory import InsufficientStockError
from ..services.paging import paginate

# ==============================================================================
# ДЕТАЛІ СКЛАДУ (WAREHOUSE DETAIL)
# ==============================================================================


@login_required
def warehouse_detail(request, pk):
    """
    Сторінка конкретного складу.
    Відображає:
    1. Поточний баланс (Залишки).
    2. Історію транзакцій з фільтрами.
    """
    wh = get_object_or_404(Warehouse, pk=pk)

    # Перевірка доступу (використовуємо нову функцію, яка підніме 404, якщо немає доступу)
    enforce_warehouse_access_or_404(request.user, wh)

    # 1. Отримуємо баланс (словник {Material: quantity})
    balance_map = get_warehouse_balance(wh)

    # Формуємо список для шаблону та рахуємо загальну вартість
    balance_list = []
    total_value = Decimal("0.00")

    for mat, qty in balance_map.items():
        # Пропускаємо нульові залишки, якщо це не критично
        if qty != 0:
            # Розрахунок вартості позиції (Decimal * Decimal)
            # qty вже Decimal завдяки оновленому get_warehouse_balance
            # mat.current_avg_price теж Decimal з моделі
            val = (qty * mat.current_avg_price).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            total_value += val

            # Визначення статусу (критичний залишок чи ні)
            status = "ok"
            # Перевіряємо, чи є мін. ліміт і чи поточна кількість менша/рівна йому
            limit = mat.min_limit

            if limit and qty <= limit:
                status = "critical"

            balance_list.append(
                {
                    "id": mat.id,
                    "name": mat.name,
                    "unit": mat.unit,
                    "quantity": qty,
                    "avg_price": mat.current_avg_price,  # Додаємо про всяк випадок для відображення
                    "total_sum": val,  # Додаємо для відображення суми по рядку
                    "status": status,
                    # Зберігаємо посилання на об'єкт матеріалу для сумісності з шаблонами
                    "material": mat,
                }
            )

    # Сортуємо залишки по назві матеріалу
    balance_list.sort(key=lambda x: (x["name"].lower(), x["id"]))

    # 2. Історія транзакцій
    transactions = (
        Transaction.objects.filter(warehouse=wh)
        .select_related("material", "created_by", "order")
        .order_by("-date", "-created_at", "-id")
    )

    # Оптимізація фільтра матеріалів: показуємо тільки ті матеріали, які фігурують у транзакціях цього складу
    material_ids = transactions.values_list("material_id", flat=True).distinct()
    available_materials = Material.objects.filter(id__in=material_ids).order_by("name")

    # Фільтрація
    date_from = parse_date_param(request.GET.get("date_from"))
    date_to = parse_date_param(request.GET.get("date_to"))
    t_type = request.GET.get("type")
    material_id = requested_id(request, "material")

    if date_from:
        transactions = transactions.filter(date__gte=date_from)
    if date_to:
        transactions = transactions.filter(date__lte=date_to)

    # Логіка фільтрації за типом
    if t_type:
        # Підтримка 'TRANSFER' для backward compatibility, але основний 'MOVE'
        if t_type == "MOVE" or t_type == "TRANSFER":
            # Якщо користувач хоче бачити переміщення - шукаємо записи з group_id
            transactions = transactions.filter(transfer_group_id__isnull=False)
        else:
            # Інакше фільтруємо за прямим типом (IN, OUT, LOSS)
            transactions = transactions.filter(transaction_type=t_type)

    if material_id:
        transactions = transactions.filter(material_id=material_id)

    stock_page = paginate(
        request, balance_list, per_page=100, param="stock_page", anchor="stock"
    )
    history_page = paginate(request, transactions, anchor="history")

    return render(
        request,
        "warehouse/warehouse_detail.html",
        {
            "warehouse": wh,
            "stock_list": stock_page,
            "transactions": history_page,
            "paged": stock_page.has_other_pages() or history_page.has_other_pages(),
            "total_value": total_value,
            "materials": available_materials,  # Оптимізований список матеріалів для фільтру
            "f_date_from": date_from,
            "f_date_to": date_to,
            "f_type": t_type,
            "f_material": material_id or "",
            "page_title": f"{wh.name} - Деталі",
        },
    )


# ==============================================================================
# ДЕТАЛІ ТРАНЗАКЦІЇ
# ==============================================================================


@login_required
def transaction_detail(request, pk):
    """
    Детальний перегляд однієї транзакції.
    """
    trans = get_object_or_404(
        Transaction.objects.select_related(
            "material", "warehouse", "created_by", "order"
        ),
        pk=pk,
    )

    # Перевірка доступу до складу транзакції
    enforce_warehouse_access_or_404(request.user, trans.warehouse)

    # Розрахунок загальної суми транзакції (Decimal)
    price = trans.price or Decimal("0.00")
    total_sum = (trans.quantity * price).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    # Прапорець, чи це переміщення
    is_transfer = bool(trans.transfer_group_id)

    return render(
        request,
        "warehouse/transaction_detail.html",
        {"trans": trans, "total_sum": total_sum, "is_transfer": is_transfer},
    )


@staff_required
def edit_transaction(request, pk):
    """Менеджер виправляє кількість або дату вже проведеної операції."""
    trans = get_object_or_404(
        Transaction.objects.select_related("material", "warehouse", "order"), pk=pk
    )
    enforce_warehouse_access_or_404(request.user, trans.warehouse)

    old_quantity = trans.quantity  # форма запише в trans введене значення
    form = TransactionCorrectionForm(request.POST or None, instance=trans)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            changes = inventory.correct_transaction(
                trans,
                request.user,
                data["quantity"],
                data["date"],
                data["reason"],
                price=data.get("price"),
            )
        except InsufficientStockError as e:
            form.add_error(
                "quantity",
                f"Так на «{e.warehouse.name}» забракне товару: зараз там "
                f"{inventory.format_qty(e.available_qty)} {e.material.unit}, а решту "
                "вже витрачено або переміщено. Спершу виправте ті операції.",
            )
        except ValueError as e:
            form.add_error(None, str(e))
        else:
            if changes:
                log_audit(
                    request,
                    "UPDATE",
                    trans,
                    new_val="Операцію виправлено"
                    + (f". Причина: {data['reason']}" if data["reason"] else ""),
                    changed_fields=changes,
                )
                messages.success(request, "Операцію виправлено, залишок перераховано.")
            else:
                messages.info(request, "Ви нічого не змінили.")
            if trans.order_id:
                return redirect("manager_order_detail", pk=trans.order_id)
            return redirect("transaction_detail", pk=trans.pk)

    return render(
        request,
        "warehouse/transaction_edit.html",
        {
            "trans": trans,
            "form": form,
            "old_quantity": old_quantity,
            "today": timezone.localdate().isoformat(),
        },
    )


# ==============================================================================
# ДОДАВАННЯ ТРАНЗАКЦІЇ (РУЧНЕ)
# ==============================================================================


def _render_transaction_form(request, form, selected_type="OUT", selected_date=None):
    """Форма операції. Прораб бачить у списку лише свої склади, також після помилки."""
    form.fields["warehouse"].queryset = get_allowed_warehouses(request.user)
    return render(
        request,
        "warehouse/transaction_form.html",
        {
            "form": form,
            "selected_type": selected_type,
            "selected_date": selected_date or timezone.localdate().isoformat(),
            "today": timezone.localdate().isoformat(),
        },
    )


def _requested_material(request):
    """
    Матеріал із посилання: ?material=<id> (кнопка «Списати», QR-етикетка)
    або ?article=<артикул> (штрих-код). None, якщо не вказано або не знайдено.
    """
    material_id = request.GET.get("material", "")
    article = request.GET.get("article", "").strip()
    material = None
    if material_id.isdecimal() and len(material_id) < 19:
        material = Material.objects.filter(pk=int(material_id)).first()
    elif article:
        material = Material.objects.filter(article__iexact=article).first()
    if material is None and (material_id or article):
        messages.warning(request, "Матеріал із цього коду не знайдено. Оберіть його.")
    return material


@login_required
def add_transaction(request):
    """
    Ручне створення запису: Прихід, Списання (Роботи), Втрати.
    НЕ створює переміщення (для цього є окрема в'юха).
    """
    if request.method == "POST":
        form = TransactionForm(request.POST, request.FILES)

        # Видалено обмеження queryset тут для POST, щоб form.is_valid() пройшов,
        # навіть якщо користувач маніпулював ID або форма рендериться заново.
        # Перевірка доступу буде виконана нижче через enforce_warehouse_access_or_404.

        if form.is_valid():
            data = form.cleaned_data
            wh = data["warehouse"]

            # Перевірка доступу до складу
            # Це викликає 404, якщо користувач не має прав на цей склад
            enforce_warehouse_access_or_404(request.user, wh)

            # Ручний прихід (коригування залишку з довільною ціною) змінює середню ціну
            # матеріалу для всієї компанії, тому його робить лише менеджер.
            # Прораб отримує товар через прийом заявки. У шаблоні кнопка вже схована.
            if data["transaction_type"] == "IN" and not request.user.is_staff:
                raise PermissionDenied("Ручний прихід може вносити лише менеджер.")

            try:
                # Використовуємо inventory services замість ручного створення
                t_type = data["transaction_type"]

                tx_date = data["date"] or timezone.localdate()

                if t_type == "IN":
                    inventory.create_incoming(
                        material=data["material"],
                        warehouse=wh,
                        quantity=data["quantity"],
                        user=request.user,
                        price=data["price"],
                        description=data["description"],
                        date=tx_date,
                        photo=data.get("photo"),
                    )
                    action_msg = "✅ Прихід успішно створено!"
                    data["material"].refresh_from_db()
                    if not data["material"].current_avg_price:
                        messages.warning(
                            request,
                            "Ціни цього матеріалу ще немає, тож він рахується по 0 грн. "
                            "Коли дізнаєтеся її, відкрийте цей прихід і натисніть "
                            "«Виправити або видалити».",
                        )

                elif t_type in ["OUT", "LOSS"]:
                    # Спроба створити списання з перевіркою залишків
                    inventory.create_writeoff(
                        transaction_type=t_type,
                        material=data["material"],
                        warehouse=wh,
                        quantity=data["quantity"],
                        user=request.user,
                        description=data["description"],
                        date=tx_date,
                        stage=data.get("stage"),  # Тільки для OUT
                        photo=data.get("photo"),
                    )
                    action_msg = f"✅ {'Списання' if t_type == 'OUT' else 'Втрати'} успішно проведено!"
                else:
                    # Якщо раптом прилетів TRANSFER або щось інше
                    raise ValidationError("Невірний тип транзакції для цієї форми.")

                log_audit(
                    request,
                    "CREATE",
                    new_val=f"{t_type}: {data['material'].name} x {data['quantity']} on {wh.name}",
                )
                messages.success(request, action_msg)
                return redirect("warehouse_detail", pk=wh.id)

            except InsufficientStockError as e:
                # Обробка помилки нестачі товару
                messages.error(request, str(e))
            except ValidationError as e:
                messages.error(request, str(e))
            except Exception:
                logger.exception(
                    f"Transaction creation failed for user {request.user.id}"
                )
                messages.error(
                    request, "Помилка при створенні транзакції. Спробуйте ще раз."
                )
        return _render_transaction_form(
            request,
            form,
            selected_type=request.POST.get("transaction_type"),
            selected_date=request.POST.get("date"),
        )
    else:
        # GET request
        # Ручний прихід робить менеджер, а прораб приймає товар за заявкою
        if request.GET.get("type") == "IN" and not request.user.is_staff:
            return redirect("foreman_receive")

        form = TransactionForm()
        # Передзаповнення з URL параметрів (наприклад, з QR-коду)
        t_type = request.GET.get("type")

        if t_type not in ("OUT", "LOSS", "IN"):
            t_type = "OUT"

        material = _requested_material(request)
        if material:
            form.fields["material"].initial = material.pk

        # Активний склад з сесії
        active_wh_id = request.session.get("active_warehouse_id")
        if active_wh_id:
            # Перевіряємо, чи є доступ до активного складу
            if get_allowed_warehouses(request.user).filter(pk=active_wh_id).exists():
                form.fields["warehouse"].initial = active_wh_id

    return _render_transaction_form(request, form, selected_type=t_type)


# ==============================================================================
# ПЕРЕМІЩЕННЯ (TRANSFER)
# ==============================================================================


class TransferForm(forms.Form):
    source_warehouse = forms.ModelChoiceField(
        queryset=Warehouse.objects.none(), label="Зі складу"
    )
    # ТІЛЬКИ ДОЗВОЛЕНІ СКЛАДИ ДЛЯ ПРИЗНАЧЕННЯ (по замовчуванню none, заповниться у view)
    target_warehouse = forms.ModelChoiceField(
        queryset=Warehouse.objects.none(), label="На склад"
    )
    material = forms.ModelChoiceField(
        queryset=Material.objects.order_by("name"),
        label="Матеріал",
        widget=forms.Select(attrs={"class": "tom-select"}),
    )

    # DECIMAL UPDATE
    quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=14,
        decimal_places=3,
        label="Кількість",
        widget=forms.NumberInput(attrs={"step": "0.001", "inputmode": "decimal"}),
    )

    date = forms.DateField(
        initial=timezone.localdate,
        validators=[validate_operation_date],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        label="Дата",
    )
    description = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 2}), required=False, label="Коментар"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            css = "form-select" if name.endswith("warehouse") else "form-control"
            if name != "material":
                field.widget.attrs["class"] = css


@login_required
def add_transfer(request):
    """
    Створення переміщення між складами.
    Використовує inventory.create_transfer (створює OUT + IN).
    """
    allowed_whs = get_allowed_warehouses(request.user)

    if request.method == "POST":
        form = TransferForm(request.POST)
        # Підставляємо дозволені склади для валідації
        form.fields["source_warehouse"].queryset = allowed_whs
        # Для цільового складу логіка може відрізнятись:
        # Можна дозволити відправляти на будь-який склад (Warehouse.objects.all()) або тільки на свої.
        # Зазвичай відправляти можна куди завгодно, але бачити залишки - тільки свої.
        # Проте за завданням "звичайний користувач не повинен бачити чужі склади в dropdown".
        # Тому обмежуємо і цільовий склад.
        form.fields["target_warehouse"].queryset = allowed_whs

        if form.is_valid():
            data = form.cleaned_data
            source = data["source_warehouse"]
            target = data["target_warehouse"]

            # Додаткова перевірка доступу до джерела (хоча queryset вже фільтрує)
            enforce_warehouse_access_or_404(request.user, source)

            if source == target:
                messages.error(
                    request, "Склад-джерело і призначення не можуть співпадати."
                )
            else:
                try:
                    inventory.create_transfer(
                        user=request.user,
                        material=data["material"],
                        source_warehouse=source,
                        target_warehouse=target,
                        quantity=data["quantity"],  # Вже Decimal
                        description=data["description"],
                        date=data["date"],
                    )

                    log_audit(
                        request,
                        "CREATE",
                        new_val=f"Transfer: {data['material']} {source}->{target}",
                    )
                    messages.success(request, "✅ Переміщення успішно виконано!")
                    # Журнал переміщень прорабу закритий, тому він повертається на свій склад
                    if can_view_reports(request.user):
                        return redirect("transfer_journal")
                    return redirect("foreman_storage")

                except InsufficientStockError as e:
                    # Обробка помилки нестачі товару при переміщенні
                    messages.error(request, str(e))
                    # Повертаємось на сторінку (не редірект), щоб зберегти введені дані (на жаль, для Form дані не зберігаються автоматично при render, але повідомлення буде видно)
                    # Щоб зберегти дані, треба передати form у render
                    # form вже містить POST дані

                    # Також треба не забути про stock_json для JS
                    stock_json = get_stock_json(request.user)
                    return render(
                        request,
                        "warehouse/transfer_form.html",
                        {
                            "form": form,
                            "stock_json": stock_json,
                            "page_title": "Переміщення матеріалів",
                        },
                    )

                except ValidationError as e:
                    messages.error(request, str(e))
                except Exception:
                    logger.exception(
                        f"Transfer creation failed for user {request.user.id}"
                    )
                    messages.error(
                        request, "Помилка при переміщенні. Спробуйте ще раз."
                    )
    else:
        form = TransferForm(
            initial={"source_warehouse": request.session.get("active_warehouse_id")}
        )
        # Фільтруємо склади (ТІЛЬКИ ДОЗВОЛЕНІ)
        form.fields["source_warehouse"].queryset = allowed_whs
        form.fields["target_warehouse"].queryset = allowed_whs

    # Словник залишків для JS (щоб показувати на льоту доступність)
    # get_stock_json вже user-aware завдяки змінам в utils.py
    stock_json = get_stock_json(request.user)

    return render(
        request,
        "warehouse/transfer_form.html",
        {
            "form": form,
            "stock_json": stock_json,
            "page_title": "Переміщення матеріалів",
        },
    )


# Alias for compatibility with warehouse/urls.py
create_transfer_view = add_transfer
