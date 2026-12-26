from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.db.models import Sum, F, DecimalField, ExpressionWrapper
from django.utils import timezone
from ..models import Transaction, StageLimit

# Імпортуємо правильні функції з utils
from .utils import (
    report_warehouses,
    get_multi_warehouse_balance,
    restrict_report_qs,
    get_stage_fact_map,
    work_writeoffs_qs,
)


@login_required
def project_dashboard(request):
    """
    Головна панель управління проектом (Інвестор/Власник).
    """
    # FIX: PostgreSQL потребує ExpressionWrapper для множення Float * Decimal
    # Визначаємо вираз один раз, щоб використовувати його повторно
    spent_expr = ExpressionWrapper(
        F("quantity") * F("price"),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )

    # 1. Гроші (Витрати)
    # Не-staff бачить лише дані своїх складів
    user_txs = restrict_report_qs(Transaction.objects.all(), request.user)
    # Переміщення між складами не є витратами, тому їх не рахуємо (як у звіті порівняння об'єктів)
    spent_txs = work_writeoffs_qs(user_txs)

    total_spent = spent_txs.aggregate(s=Sum(spent_expr))["s"] or 0

    # 2. Витрати за місяць
    start_month = timezone.localdate().replace(day=1)
    spent_this_month = (
        spent_txs.filter(date__gte=start_month).aggregate(s=Sum(spent_expr))["s"] or 0
    )

    # 3. Критичні залишки
    critical_items = []
    warehouses = list(report_warehouses(request.user))
    # Залишки всіх складів двома запитами замість окремих запитів на кожен склад
    balances = get_multi_warehouse_balance(warehouses)

    for wh in warehouses:
        balance = balances.get(wh.id, {})

        for material, qty in balance.items():
            # 🔥 ВИПРАВЛЕНО: material - це об'єкт моделі, використовуємо getattr замість .get()
            # Також підтримуємо обидва варіанти назви поля (min_limit або min_stock)
            min_limit = getattr(material, "min_limit", 0) or getattr(
                material, "min_stock", 0
            )

            if min_limit > 0 and qty <= min_limit:
                critical_items.append(
                    {
                        "warehouse": wh.name,
                        "material": material.name,
                        "quantity": qty,
                        "unit": material.unit,
                        "min_limit": min_limit,
                    }
                )

    # 4. Бетонування (KPI) - Приклад
    concrete_stages = []
    # Беремо ліміти для етапів
    limits = list(
        restrict_report_qs(
            StageLimit.objects.select_related("stage", "material"),
            request.user,
            "stage__warehouse",
        ).order_by("stage__id")[:6]
    )
    fact_map = get_stage_fact_map(limits)

    for lim in limits:
        fact = fact_map.get((lim.stage_id, lim.material_id), 0)

        percent = (fact / lim.planned_quantity * 100) if lim.planned_quantity > 0 else 0

        concrete_stages.append(
            {
                "name": lim.stage.name,
                "plan": int(lim.planned_quantity),
                "fact": int(fact),
                "percent": int(percent),
            }
        )

    # 5. Останні події
    recent_logs = []
    last_txs = user_txs.select_related("created_by", "material").order_by(
        "-created_at"
    )[:5]
    for tx in last_txs:
        t_type = (
            "Переміщення" if tx.transfer_group_id else tx.get_transaction_type_display()
        )

        recent_logs.append(
            {
                "title": f"{t_type}: {tx.material.name}",
                "desc": f"{tx.quantity} {tx.material.unit} — {tx.created_by.get_full_name() if tx.created_by else 'Система'}",
                "time": tx.created_at,
            }
        )

    return render(
        request,
        "warehouse/project_dashboard.html",
        {
            "total_spent": total_spent,
            "spent_this_month": spent_this_month,
            "critical_items": critical_items,
            "concrete_stages": concrete_stages,
            "recent_logs": recent_logs,
        },
    )
