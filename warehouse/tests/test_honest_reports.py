"""
Звіти показують те, що є в базі: проблеми, критичні залишки, план і факт, фільтри.
"""

import io
from datetime import timedelta
from decimal import Decimal

import openpyxl
from django.urls import reverse
from django.utils import timezone

from warehouse.models import (
    AuditLog,
    Category,
    ConstructionStage,
    Material,
    Order,
    OrderItem,
    StageLimit,
    Transaction,
)
from warehouse.services import inventory

from .base import BaseTestCase


def excel_rows(response):
    sheet = openpyxl.load_workbook(io.BytesIO(response.content)).active
    return [row for row in sheet.iter_rows(min_row=2, values_only=True)]


class ReportCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.login_staff()

    def get(self, name, **params):
        response = self.client.get(reverse(name), params)
        self.assertEqual(response.status_code, 200)
        return response

    def writeoff(self, qty, days_ago=0, material=None, warehouse=None, **kwargs):
        txn = inventory.create_writeoff(
            material or self.mat_cement,
            warehouse or self.wh_main,
            qty,
            self.staff_user,
            **kwargs,
        )
        date = self.today - timedelta(days=days_ago)
        Transaction.objects.filter(pk=txn.pk).update(date=date)
        return txn


class ProblemAreasTests(ReportCase):
    def test_every_open_overdue_order_is_listed(self):
        yesterday = self.today - timedelta(days=1)
        for status, _ in Order.STATUS_CHOICES:
            order = self.make_order(status=status)
            Order.objects.filter(pk=order.pk).update(expected_date=yesterday)
        statuses = {o.status for o in self.get("problem_areas").context["overdue"]}
        self.assertEqual(statuses, {"new", "rfq", "approved", "purchasing", "transit"})

    def test_object_over_budget(self):
        self.add_stock(qty=100, price=Decimal("10"))
        self.writeoff(30)
        for limit, shown in ((300, []), (200, [self.wh_main.name])):
            self.wh_main.budget_limit = Decimal(limit)
            self.wh_main.save()
            items = self.get("problem_areas").context["critical_wh"]
            self.assertEqual([i["name"] for i in items], shown)
        self.assertEqual((items[0]["overrun"], items[0]["percent"]), (100, 150))
        self.assertEqual(items[0]["top_expenses"][0]["total"], 300)

    def test_objects_without_budget_are_named(self):
        no_budget = self.get("problem_areas").context["no_budget"]
        self.assertEqual(no_budget, [self.wh_other.name])

    def test_shortage_is_shown_per_item(self):
        order = self.make_order(status="completed")
        order.items.all().delete()
        OrderItem.objects.create(
            order=order,
            material=self.mat_cement,
            quantity=10,
            quantity_fact=7,
            supplier_price=Decimal("5"),
        )
        OrderItem.objects.create(
            order=order, material=self.mat_brick, quantity=4, quantity_fact=4
        )
        (row,) = self.get("problem_areas").context["shortages"]
        self.assertEqual(row["item"].material, self.mat_cement)
        self.assertEqual((row["missing"], row["sum"]), (3, 15))

    def test_losses_are_grouped_by_object(self):
        self.add_stock(qty=100, price=Decimal("10"))
        for qty in (2, 3):
            self.writeoff(qty, transaction_type="LOSS")
        self.writeoff(50)
        (row,) = self.get("problem_areas").context["loss_by_wh"]
        self.assertEqual((row["count"], row["total_loss_sum"]), (2, 50))


class PlanFactTests(ReportCase):
    def setUp(self):
        super().setUp()
        self.stage = ConstructionStage.objects.create(
            warehouse=self.wh_main, name="Фундамент"
        )
        self.add_stock(qty=1000, price=Decimal("1"))

    def limit(self, material, plan):
        return StageLimit.objects.create(
            stage=self.stage, material=material, planned_quantity=plan
        )

    def test_overrun_of_any_material_is_visible(self):
        self.limit(self.mat_cement, 10)
        self.limit(self.mat_brick, 10)
        self.writeoff(12, stage=self.stage)
        response = self.get("plan_fact_report")
        self.assertEqual(
            [(r["material"], r["fact"], r["status"]) for r in response.context["rows"]],
            [("Cement", 12, "over"), ("Brick", 0, "ok")],
        )
        self.assertEqual(response.context["over_count"], 1)

    def test_writeoffs_outside_the_plan_are_counted(self):
        self.limit(self.mat_brick, 10)
        self.writeoff(1)
        self.writeoff(1, stage=self.stage)
        context = self.get("plan_fact_report").context
        self.assertEqual(context["without_stage_count"], 1)
        self.assertEqual(context["unplanned_count"], 1)

    def test_filters_and_excel(self):
        category = Category.objects.create(name="Лише цегла")
        self.mat_brick.category = category
        self.mat_brick.save()
        self.limit(self.mat_cement, 10)
        self.limit(self.mat_brick, 10)
        response = self.get("plan_fact_report", category=category.pk)
        self.assertEqual([r["material"] for r in response.context["rows"]], ["Brick"])
        response = self.get("plan_fact_report", warehouse=self.wh_site.pk)
        self.assertEqual(response.context["rows"], [])
        response = self.get("plan_fact_report", category=category.pk, export="excel")
        self.assertEqual([row[2] for row in excel_rows(response)], ["Brick"])

    def test_foreman_sees_only_own_objects(self):
        self.limit(self.mat_cement, 10)
        site_stage = ConstructionStage.objects.create(
            warehouse=self.wh_site, name="Стіни"
        )
        StageLimit.objects.create(
            stage=site_stage, material=self.mat_brick, planned_quantity=1
        )
        own = set(self.foreman_user.profile.warehouses.values_list("name", flat=True))
        self.login_foreman()
        rows = self.get("plan_fact_report").context["rows"]
        self.assertTrue(rows)
        self.assertLessEqual({r["warehouse"] for r in rows}, own)

    def test_only_poured_concrete_counts_as_concrete(self):
        names = {
            "Бетон М300": True,
            "Товарний бетон В25": True,
            "Бетонна суміш": True,
            "Газобетон 200 мм": False,
            "Бетонозмішувач": False,
            "Залізобетонна палиця": False,
        }
        for name in names:
            material = Material.objects.create(name=name, unit="м3")
            self.limit(material, 1)
        rows = self.get("concrete_analytics").context["report_data"]
        self.assertEqual(
            {row["material"] for row in rows}, {n for n, yes in names.items() if yes}
        )
        stages = self.get("project_dashboard").context["concrete_stages"]
        self.assertEqual(len(stages), 3)


class FilterTests(ReportCase):
    def test_stock_balance_category_and_excel(self):
        category = Category.objects.create(name="Лише цегла")
        self.mat_brick.category = category
        self.mat_brick.save()
        self.add_stock()
        self.add_stock(material=self.mat_brick)
        response = self.get("stock_balance_report", category=category.pk)
        self.assertEqual(
            [r["material"] for r in response.context["report_data"]], ["Brick"]
        )
        response = self.get(
            "stock_balance_report", category=category.pk, export="excel"
        )
        cells = {cell for row in excel_rows(response) for cell in row}
        self.assertIn("Brick", cells)
        self.assertNotIn("Cement", cells)

    def test_writeoff_excel_link_keeps_every_filter(self):
        self.add_stock(price=Decimal("1"))
        self.writeoff(5, days_ago=30)
        self.writeoff(3, transaction_type="LOSS")
        day = self.today.isoformat()
        response = self.get(
            "writeoff_report", date_from=day, reason="LOSS", warehouse=self.wh_main.pk
        )
        self.assertContains(response, f'value="{day}"')
        self.assertContains(
            response,
            f"?export=excel&date_from={day}&reason=LOSS&warehouse={self.wh_main.pk}",
        )

    def test_dates_stay_in_every_form(self):
        day = self.today.isoformat()
        for name in (
            "movement_history",
            "order_list",
            "planning_report",
            "procurement_journal",
            "financial_report",
            "suppliers_rating",
            "transfer_analytics",
            "transfer_journal",
            "writeoff_report",
        ):
            with self.subTest(name):
                self.assertContains(self.get(name, date_from=day), f'value="{day}"')

    def test_procurement_journal_by_date(self):
        old, new = (self.make_order(status="completed") for _ in range(2))
        Order.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=10)
        )
        day = (self.today - timedelta(days=1)).isoformat()
        orders = self.get("procurement_journal", date_from=day).context["orders"]
        self.assertEqual(list(orders), [new])

    def test_audit_log_by_date(self):
        AuditLog.objects.all().delete()
        old = AuditLog.objects.create(user=self.staff_user, action_type="UPDATE")
        AuditLog.objects.filter(pk=old.pk).update(
            timestamp=timezone.now() - timedelta(days=5)
        )
        new = AuditLog.objects.create(user=self.staff_user, action_type="UPDATE")
        self.login_super()
        logs = self.get("global_audit_log", date=self.today.isoformat()).context["logs"]
        self.assertIn(new, logs)
        self.assertNotIn(old, logs)

    def test_movement_history_by_material_name(self):
        self.add_stock()
        self.add_stock(material=self.mat_brick)
        history = self.get("movement_history", material="bri").context["history"]
        self.assertEqual({t.material.name for t in history}, {"Brick"})

    def test_paging_keeps_every_filter(self):
        for _ in range(51):
            self.add_stock()
        day = self.today.isoformat()
        response = self.get("movement_history", date_from=day, material="cem")
        self.assertContains(response, f"?date_from={day}&amp;material=cem&amp;page=2")

    def test_bad_values_are_not_server_errors(self):
        for name in ("stock_balance_report", "writeoff_report", "plan_fact_report"):
            with self.subTest(name):
                url = reverse(name)
                self.assertEqual(
                    self.client.get(url, {"warehouse": "abc"}).status_code, 404
                )
        url = reverse("warehouse_detail", args=[self.wh_main.pk])
        self.assertEqual(self.client.get(url, {"date_from": "abc"}).status_code, 200)
        self.assertEqual(self.client.get(url, {"material": "abc"}).status_code, 404)


class EmptyFiguresTests(ReportCase):
    def test_comparison_shows_what_is_left(self):
        self.wh_main.budget_limit = Decimal("200")
        self.wh_main.save()
        self.add_stock(price=Decimal("10"))
        self.writeoff(30)
        response = self.get("objects_comparison")
        rows = {row["name"]: row for row in response.context["data"]}
        self.assertEqual(rows[self.wh_main.name]["diff"], -100)
        self.assertEqual(rows[self.wh_main.name]["percent"], 150)
        self.assertContains(response, "width: 100%")
        self.assertContains(response, "не задано")

    def test_profile_counts_own_work_and_transfer_once(self):
        self.add_stock(user=self.staff_user)
        inventory.create_transfer(
            self.staff_user, self.mat_cement, self.wh_main, self.wh_site, 6
        )
        self.make_order(user=self.staff_user)
        context = self.get("profile").context
        self.assertEqual(context["my_orders_count"], 1)
        self.assertEqual(context["my_transactions_count"], 2)
