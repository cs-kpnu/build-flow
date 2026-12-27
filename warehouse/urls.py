from django.urls import path

# 🔥 Модульні імпорти views
from .views import (
    foreman,
    general,
    manage,
    manager,
    orders,
    people,
    reports,
    stocktake,
    transactions,
)
from .views.project_dashboard import project_dashboard
from .views.concrete_analytics import concrete_analytics
from .views.plan_fact import plan_fact_report
from .views.rebar_analytics import rebar_analytics
from .views.mechanisms_analytics import mechanisms_analytics
from .views.utils import ajax_warehouse_stock, ajax_materials

# Імпортуємо нову view home (диспетчер)
from .views.home import home as home_view

urlpatterns = [
    # ==============================================================================
    # ГОЛОВНА СТОРІНКА (HOME / DISPATCHER)
    # ==============================================================================
    # Головний URL '/' тепер веде на home_view, який перенаправляє за роллю
    path("", home_view, name="home"),
    # Старий index перенесено на /dashboard/ (але name='index' збережено для шаблонів)
    path("dashboard/", general.index, name="index"),
    # ==============================================================================
    # AJAX API (ДЛЯ JS)
    # ==============================================================================
    path("ajax/load-stages/", general.load_stages, name="ajax_load_stages"),
    path(
        "ajax/warehouse/<int:warehouse_id>/stock/",
        ajax_warehouse_stock,
        name="ajax_warehouse_stock",
    ),
    # AJAX API для матеріалів
    path("ajax/materials/", ajax_materials, name="ajax_materials"),
    # ==============================================================================
    # РОБОЧИЙ СТІЛ МЕНЕДЖЕРА (MANAGER)
    # ==============================================================================
    path("manager/dashboard/", manager.manager_dashboard, name="manager_dashboard"),
    # Список заявок (Order List)
    path("manager/orders/", orders.order_list, name="order_list"),
    path(
        "manager/order/<int:pk>/",
        manager.manager_order_detail,
        name="manager_order_detail",
    ),
    # Канонічні дії менеджера для створення/редагування заявок (Order + Items)
    path("order/create/", orders.create_order, name="create_order"),
    # (B) Відновлено маршрут edit_order
    path("order/<int:pk>/edit/", orders.edit_order, name="edit_order"),
    path("order/<int:pk>/delete/", orders.delete_order, name="delete_order"),
    # Обробка заявки (погодження/відхилення)
    path(
        "manager/order/<int:pk>/approve/", manager.order_approve, name="order_approve"
    ),
    path("manager/order/<int:pk>/reject/", manager.order_reject, name="order_reject"),
    path(
        "manager/order/<int:pk>/to-purchasing/",
        manager.order_to_purchasing,
        name="order_to_purchasing",
    ),
    path("manager/order/<int:pk>/prices/", manager.order_prices, name="order_prices"),
    # Split Order (Розділення заявки)
    path("manager/order/<int:pk>/split/", manager.split_order, name="split_order"),
    # ==============================================================================
    # ЛОГІСТИКА
    # ==============================================================================
    # (C) Логістика: Канонічний маршрут
    path("logistics/", orders.logistics_monitor, name="logistics_monitor"),
    # (C) Логістика: Alias з іншим URL для усунення помилки NoReverseMatch та дублювання URL
    path("logistics/dashboard/", orders.logistics_monitor, name="logistics_dashboard"),
    path(
        "order/<int:pk>/mark_shipped/",
        orders.mark_order_shipped,
        name="mark_order_shipped",
    ),
    path(
        "order/<int:pk>/confirm_receipt/",
        orders.confirm_receipt,
        name="confirm_receipt",
    ),
    # ==============================================================================
    # СКЛАД (TRANSACTIONS)
    # ==============================================================================
    path("warehouse/<int:pk>/", transactions.warehouse_detail, name="warehouse_detail"),
    path(
        "transaction/<int:pk>/",
        transactions.transaction_detail,
        name="transaction_detail",
    ),
    path("transaction/add/", transactions.add_transaction, name="add_transaction"),
    path(
        "transaction/<int:pk>/edit/",
        transactions.edit_transaction,
        name="edit_transaction",
    ),
    # Переміщення (Transfers)
    path(
        "transfer/create/", transactions.create_transfer_view, name="create_transfer"
    ),  # Використовує alias у transactions.py
    # Alias для сумісності з шаблонами/тестами (add_transfer)
    path("transfer/add/", transactions.create_transfer_view, name="add_transfer"),
    # ==============================================================================
    # ПРОРАБ (FOREMAN)
    # ==============================================================================
    path("foreman/storage/", foreman.foreman_storage_view, name="foreman_storage"),
    path("foreman/receive/", foreman.foreman_receive, name="foreman_receive"),
    path(
        "foreman/order/<int:pk>/",
        foreman.foreman_order_detail,
        name="foreman_order_detail",
    ),
    path(
        "foreman/history/writeoffs/",
        foreman.writeoff_history_view,
        name="writeoff_history",
    ),
    path(
        "foreman/history/deliveries/",
        foreman.delivery_history_view,
        name="delivery_history",
    ),
    # ==============================================================================
    # МАТЕРІАЛИ (CATALOG)
    # ==============================================================================
    path("materials/", general.material_list, name="material_list"),
    path("materials/<int:pk>/", general.material_detail, name="material_detail"),
    path("stock/count/", stocktake.stock_count, name="stock_count"),
    path("stock/count/sheet/", stocktake.stock_count_sheet, name="stock_count_sheet"),
    path("materials/import/", general.import_materials, name="import_materials"),
    path(
        "materials/import/template/",
        general.import_materials_template,
        name="import_materials_template",
    ),
    path("materials/add/", manage.material_edit, name="material_create"),
    path("materials/<int:pk>/edit/", manage.material_edit, name="material_edit"),
    path("materials/<int:pk>/delete/", manage.material_delete, name="material_delete"),
    # ==============================================================================
    # ОБ'ЄКТИ, ЕТАПИ, ДОВІДНИКИ, ЛЮДИ
    # ==============================================================================
    path("objects/", manage.object_list, name="object_list"),
    path("objects/add/", manage.object_edit, name="object_create"),
    path("objects/<int:pk>/", manage.object_detail, name="object_detail"),
    path("objects/<int:pk>/edit/", manage.object_edit, name="object_edit"),
    path("objects/<int:pk>/delete/", manage.object_delete, name="object_delete"),
    path("objects/<int:object_pk>/stages/add/", manage.stage_edit, name="stage_create"),
    path("stages/<int:pk>/edit/", manage.stage_edit, name="stage_edit"),
    path("stages/<int:pk>/delete/", manage.stage_delete, name="stage_delete"),
    path("references/", manage.references, name="references"),
    path("references/categories/add/", manage.category_edit, name="category_create"),
    path("references/categories/<int:pk>/", manage.category_edit, name="category_edit"),
    path(
        "references/categories/<int:pk>/delete/",
        manage.category_delete,
        name="category_delete",
    ),
    path("references/suppliers/add/", manage.supplier_edit, name="supplier_create"),
    path("references/suppliers/<int:pk>/", manage.supplier_edit, name="supplier_edit"),
    path(
        "references/suppliers/<int:pk>/delete/",
        manage.supplier_delete,
        name="supplier_delete",
    ),
    path("people/", people.people, name="people"),
    path("people/add/", people.person_edit, name="person_create"),
    path("people/<int:pk>/", people.person_edit, name="person_edit"),
    path("people/<int:pk>/password/", people.person_password, name="person_password"),
    path("people/<int:pk>/access/", people.person_access, name="person_access"),
    # ==============================================================================
    # ЗВІТИ (REPORTS)
    # ==============================================================================
    path("reports/", reports.reports_dashboard, name="reports_dashboard"),
    path(
        "reports/stock/balance/",
        reports.stock_balance_report,
        name="stock_balance_report",
    ),
    path("reports/period/", reports.period_report, name="period_report"),
    path("reports/writeoffs/", reports.writeoff_report, name="writeoff_report"),
    # Фінанси та Планування
    path("reports/planning/", reports.planning_report, name="planning_report"),
    path("reports/suppliers/", reports.suppliers_rating, name="suppliers_rating"),
    path(
        "reports/financial/", reports.savings_report, name="financial_report"
    ),  # Alias
    path("reports/problems/", reports.problem_areas, name="problem_areas"),
    path("reports/comparison/", reports.objects_comparison, name="objects_comparison"),
    # Логістика та Історія
    path("reports/transfers/", reports.transfer_journal, name="transfer_journal"),
    path(
        "reports/transfers/analytics/",
        reports.transfer_analytics,
        name="transfer_analytics",
    ),
    path("reports/movement/", reports.movement_history, name="movement_history"),
    path(
        "reports/procurement/", reports.procurement_journal, name="procurement_journal"
    ),
    path("reports/audit/", reports.global_audit_log, name="global_audit_log"),
    # SAP Analytics
    path("reports/plan-fact/", plan_fact_report, name="plan_fact_report"),
    path("reports/rebar/", rebar_analytics, name="rebar_analytics"),
    path("reports/concrete/", concrete_analytics, name="concrete_analytics"),
    path("reports/mechanisms/", mechanisms_analytics, name="mechanisms_analytics"),
    path("dashboard/project/", project_dashboard, name="project_dashboard"),
    # ==============================================================================
    # ПРОФІЛЬ
    # ==============================================================================
    path("profile/", general.profile_view, name="profile"),
    path(
        "profile/switch-wh/<int:pk>/",
        general.switch_active_warehouse,
        name="switch_active_warehouse",
    ),
    # Друк
    path("order/<int:pk>/print/", orders.print_order_pdf, name="print_order_pdf"),
    path(
        "order/<int:pk>/qr-labels/",
        orders.print_order_qr_labels,
        name="print_order_qr_labels",
    ),
    # ==============================================================================
    # КОШИК (TRASH / SOFT-DELETE)
    # ==============================================================================
    path("trash/", orders.trash_view, name="trash"),
    path("trash/order/<int:pk>/restore/", orders.restore_order, name="restore_order"),
    path(
        "trash/order/<int:pk>/delete/",
        orders.delete_order_permanent,
        name="delete_order_permanent",
    ),
    path(
        "trash/transaction/<int:pk>/restore/",
        orders.restore_transaction,
        name="restore_transaction",
    ),
    path(
        "trash/transaction/<int:pk>/delete/",
        orders.delete_transaction_permanent,
        name="delete_transaction_permanent",
    ),
    path(
        "transaction/<int:pk>/delete/",
        orders.delete_transaction,
        name="delete_transaction",
    ),
]
