from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Exists, OuterRef
from django.shortcuts import render
from django.utils import timezone

from ..models import Category, StageLimit, Transaction
from ..services.excel_utils import create_excel_response
from .utils import (
    get_stage_fact_map,
    report_warehouses,
    requested_id,
    restrict_report_qs,
)

STATUS_LABELS = {"over": "Перевитрата", "warning": "Майже вичерпано", "ok": "Норма"}


def _status(plan, fact):
    if fact > plan:
        return "over"
    if plan and fact > plan * Decimal("0.9"):
        return "warning"
    return "ok"


@login_required
def plan_fact_report(request):
    """
    План і факт по етапах для всіх матеріалів. Звіти по бетону, арматурі й механізмах
    показують лише свою частину, а решта планів (цемент, пісок, цегла) є тільки тут.
    """
    warehouse_id = requested_id(request, "warehouse")
    category_id = requested_id(request, "category")

    limits = restrict_report_qs(
        StageLimit.objects.select_related("stage__warehouse", "material"),
        request.user,
        "stage__warehouse",
    )
    # Списане без етапу або не за планом етапу не має з чим порівняти, і про це треба сказати
    planned = StageLimit.objects.filter(
        stage=OuterRef("stage"), material=OuterRef("material")
    )
    not_compared = restrict_report_qs(
        Transaction.objects.filter(
            ~Exists(planned),
            transaction_type="OUT",
            transfer_group_id__isnull=True,
        ),
        request.user,
    )
    if warehouse_id:
        limits = limits.filter(stage__warehouse_id=warehouse_id)
        not_compared = not_compared.filter(warehouse_id=warehouse_id)
    if category_id:
        limits = limits.filter(material__category_id=category_id)
        not_compared = not_compared.filter(material__category_id=category_id)

    limits = list(
        limits.order_by("stage__warehouse__name", "stage_id", "material__name")
    )
    facts = get_stage_fact_map(limits)
    rows = []
    for limit in limits:
        plan = limit.planned_quantity
        fact = facts.get((limit.stage_id, limit.material_id), Decimal("0.000"))
        status = _status(plan, fact)
        rows.append(
            {
                "warehouse": limit.stage.warehouse.name,
                "stage": limit.stage.name,
                "material": limit.material.name,
                "unit": limit.material.unit,
                "plan": plan,
                "fact": fact,
                "left": plan - fact,
                "percent": int(fact / plan * 100) if plan else None,
                "status": status,
                "status_label": STATUS_LABELS[status],
            }
        )

    # Перевитрати першими, решта лишається за об'єктами й етапами
    rows.sort(key=lambda row: list(STATUS_LABELS).index(row["status"]))

    if request.GET.get("export") == "excel":
        return create_excel_response(
            ["Об'єкт", "Етап", "Матеріал", "Од.", "План", "Факт", "Залишок", "Стан"],
            [
                [
                    row["warehouse"],
                    row["stage"],
                    row["material"],
                    row["unit"],
                    row["plan"],
                    row["fact"],
                    row["left"],
                    row["status_label"],
                ]
                for row in rows
            ],
            f"Plan_Fact_{timezone.localdate().isoformat()}.xlsx",
            sheet_title="План і факт",
        )

    return render(
        request,
        "warehouse/plan_fact_report.html",
        {
            "rows": rows,
            "over_count": sum(row["status"] == "over" for row in rows),
            "without_stage_count": not_compared.filter(stage__isnull=True).count(),
            "unplanned_count": not_compared.filter(stage__isnull=False).count(),
            "warehouses": report_warehouses(request.user),
            "categories": Category.objects.order_by("name"),
            "f_warehouse": warehouse_id,
            "f_category": category_id,
        },
    )
