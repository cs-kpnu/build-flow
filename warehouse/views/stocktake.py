"""Інвентаризація та перенесення залишків з Excel."""

import json

from django.contrib import messages
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from ..decorators import staff_required
from ..models import Material
from ..services import stocktake
from ..services.excel_utils import create_excel_response
from .utils import get_allowed_warehouses, log_audit

TEMPLATE = "warehouse/stock_count.html"


def _selected_warehouse(request, data):
    raw = data.get("warehouse", "")
    if not raw:
        return None
    warehouse = (
        get_allowed_warehouses(request.user).filter(pk=raw).first()
        if raw.isdecimal()
        else None
    )
    if warehouse is None:
        raise Http404("Склад не знайдено.")
    return warehouse


def _sheet_rows(warehouse):
    """
    Матеріали для підрахунку: що є на складі за обліком.
    Для порожнього складу — весь каталог, щоб було куди вписати початкові залишки.
    """
    stock = {
        pk: quantity
        for pk, quantity in stocktake.stock_by_material(warehouse).items()
        if quantity
    }
    materials = Material.objects.order_by("name")
    if stock:
        materials = materials.filter(pk__in=stock)
    return [(m, stock.get(m.pk, stocktake.ZERO)) for m in materials]


@staff_required
def stock_count(request):
    """
    GET  — вибір складу, бланк і форма підрахунку.
    POST action=upload / manual — показує різницю, нічого не проводить.
    POST action=apply — проводить різницю.
    """
    data = request.POST if request.method == "POST" else request.GET
    warehouse = _selected_warehouse(request, data)
    if warehouse is None:
        return render(request, TEMPLATE, {"warehouses": _warehouses(request)})

    action = request.POST.get("action") if request.method == "POST" else None
    try:
        if action == "upload":
            uploaded = request.FILES.get("excel_file")
            if not uploaded:
                raise stocktake.StocktakeError("Виберіть файл Excel.")
            entries, errors, notes = stocktake.read_workbook(uploaded)
            return _review(request, warehouse, entries, errors, notes)
        if action == "manual":
            entries, errors = _read_manual(request.POST)
            if errors:
                return _form(request, warehouse, errors)
            return _review(request, warehouse, entries)
        if action == "apply":
            return _apply(request, warehouse)
    except stocktake.StocktakeError as e:
        messages.error(request, str(e))
    return _form(request, warehouse)


def _warehouses(request):
    return get_allowed_warehouses(request.user).order_by("name")


def _form(request, warehouse, errors=()):
    """Форма підрахунку. Після помилки введене лишається в полях."""
    rows = [
        {
            "material": material,
            "expected": expected,
            "value": request.POST.get(f"fact_{material.pk}", ""),
        }
        for material, expected in _sheet_rows(warehouse)
    ]
    return render(
        request,
        TEMPLATE,
        {
            "warehouses": _warehouses(request),
            "warehouse": warehouse,
            "rows": rows,
            "errors": errors,
        },
    )


def _read_manual(post):
    raw = {
        int(name.removeprefix("fact_")): value
        for name, value in post.items()
        if name.startswith("fact_") and name[5:].isdecimal() and value.strip()
    }
    if not raw:
        raise stocktake.StocktakeError(
            "Впишіть фактичну кількість хоча б для одного матеріалу."
        )
    entries, errors = [], []
    for material in Material.objects.filter(pk__in=raw).order_by("name"):
        try:
            fact = stocktake.parse_number(raw[material.pk], 3)
        except ValueError:
            errors.append(f"{material.name}: «{raw[material.pk][:30]}» не є числом.")
        else:
            entries.append({"material": material, "fact": fact, "price": None})
    return entries, errors


def _review(request, warehouse, entries, errors=(), notes=(), comment=""):
    rows = stocktake.compare(warehouse, entries)
    return render(
        request,
        TEMPLATE,
        {
            "step": "review",
            "warehouse": warehouse,
            "review": rows,
            "summary": stocktake.summarize(rows),
            "payload": json.dumps(stocktake.dump_rows(rows), ensure_ascii=False),
            "errors": errors,
            "notes": notes,
            "comment": comment,
        },
    )


def _apply(request, warehouse):
    comment = " ".join(request.POST.get("comment", "").split())[:120]
    try:
        payload = json.loads(request.POST.get("payload", ""))
    except ValueError:
        payload = None
    entries = stocktake.load_rows(payload)
    try:
        rows, created = stocktake.apply_count(warehouse, entries, request.user, comment)
    except stocktake.StockChanged as e:
        messages.warning(request, f"{e} Нічого не проведено, перевірте різницю ще раз.")
        return _review(
            request, warehouse, stocktake.refresh_entries(entries), comment=comment
        )

    summary = stocktake.summarize(rows)
    log_audit(
        request,
        "CREATE",
        warehouse,
        new_val=(
            f"Інвентаризація «{warehouse.name}»: надлишків {summary['surplus']}, "
            f"нестач {summary['shortage']}, нових матеріалів {summary['new']}. "
            f"{comment}"
        ).strip(),
    )
    return render(
        request,
        TEMPLATE,
        {
            "step": "done",
            "warehouse": warehouse,
            "review": rows,
            "summary": summary,
            "comment": comment,
            "today": timezone.localdate(),
        },
    )


@staff_required
def stock_count_sheet(request):
    """Бланк Excel: друкують для підрахунку або заповнюють і завантажують назад."""
    warehouse = _selected_warehouse(request, request.GET)
    if warehouse is None:
        raise Http404("Склад не вибрано.")
    headers = [
        "ID",
        "Артикул",
        "Назва",
        "Од.",
        "За обліком",
        "Фактично",
        "Ціна, грн (лише для нового товару)",
    ]
    rows = [
        [m.pk, m.article or "", m.name, m.unit, float(expected), None, None]
        for m, expected in _sheet_rows(warehouse)
    ]
    filename = f"Stock_Count_{warehouse.pk}_{timezone.localdate():%Y-%m-%d}.xlsx"
    return create_excel_response(headers, rows, filename, sheet_title="Інвентаризація")
