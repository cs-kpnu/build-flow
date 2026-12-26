"""
Тести виправлень з огляду безпеки та прав доступу.
"""

from decimal import Decimal

from django.urls import reverse

from warehouse.models import ConstructionStage, Material, Order, StageLimit, Transaction
from warehouse.tests.base import BaseTestCase


class OrderListScopingTests(BaseTestCase):
    def test_foreman_sees_only_orders_of_own_warehouses(self):
        own = self.make_order(warehouse=self.wh_main)
        foreign = self.make_order(warehouse=self.wh_other, user=self.staff_user)
        self.login_foreman()
        resp = self.client.get(reverse("order_list"))
        self.assertEqual(resp.status_code, 200)
        ids = {o.id for o in resp.context["orders"]}
        self.assertIn(own.id, ids)
        self.assertNotIn(foreign.id, ids)

    def test_staff_still_sees_all_orders(self):
        own = self.make_order(warehouse=self.wh_main)
        foreign = self.make_order(warehouse=self.wh_other, user=self.staff_user)
        self.login_staff()
        resp = self.client.get(reverse("order_list"))
        ids = {o.id for o in resp.context["orders"]}
        self.assertTrue({own.id, foreign.id} <= ids)

    def test_invalid_date_filter_does_not_crash(self):
        self.login_staff()
        resp = self.client.get(
            reverse("order_list"), {"date_from": "not-a-date", "date_to": "2026-13-45"}
        )
        self.assertEqual(resp.status_code, 200)


class DuplicateCheckAccessTests(BaseTestCase):
    def test_foreign_warehouse_is_hidden(self):
        self.make_order(warehouse=self.wh_other, user=self.staff_user)
        self.login_foreman()
        resp = self.client.get(
            reverse("check_order_duplicates"), {"warehouse": self.wh_other.pk}
        )
        self.assertEqual(resp.json(), {"exists": False})

    def test_own_warehouse_is_shown(self):
        self.make_order(warehouse=self.wh_main)
        self.login_foreman()
        resp = self.client.get(
            reverse("check_order_duplicates"), {"warehouse": self.wh_main.pk}
        )
        self.assertTrue(resp.json()["exists"])

    def test_bad_warehouse_param(self):
        self.login_foreman()
        resp = self.client.get(reverse("check_order_duplicates"), {"warehouse": "abc"})
        self.assertEqual(resp.json(), {"exists": False})


class StateChangingRequestsRequirePostTests(BaseTestCase):
    def test_delete_order_via_get_is_rejected(self):
        order = self.make_order(status="new")
        self.login_staff()
        resp = self.client.get(reverse("delete_order", args=[order.pk]))
        self.assertEqual(resp.status_code, 405)
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())

    def test_restore_order_requires_post(self):
        order = self.make_order(status="new")
        order.delete()
        self.login_staff()
        resp = self.client.get(reverse("restore_order", args=[order.pk]))
        self.assertEqual(resp.status_code, 405)
        self.assertFalse(Order.objects.filter(pk=order.pk).exists())
        self.client.post(reverse("restore_order", args=[order.pk]))
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())

    def test_restore_transaction_requires_post(self):
        txn = self.add_stock(qty=5)
        txn.delete()
        self.login_staff()
        resp = self.client.get(reverse("restore_transaction", args=[txn.pk]))
        self.assertEqual(resp.status_code, 405)
        self.client.post(reverse("restore_transaction", args=[txn.pk]))
        self.assertTrue(Transaction.objects.filter(pk=txn.pk).exists())

    def test_delete_transaction_requires_post(self):
        txn = self.add_stock(qty=5)
        self.login_staff()
        resp = self.client.get(reverse("delete_transaction", args=[txn.pk]))
        self.assertEqual(resp.status_code, 405)
        self.assertTrue(Transaction.objects.filter(pk=txn.pk).exists())

    def test_delete_transaction_ignores_external_next(self):
        txn = self.add_stock(qty=5)
        self.login_staff()
        resp = self.client.post(
            reverse("delete_transaction", args=[txn.pk]),
            {"next": "https://evil.example.com/"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("index"))

    def test_delete_transaction_keeps_local_next(self):
        txn = self.add_stock(qty=5)
        self.login_staff()
        resp = self.client.post(
            reverse("delete_transaction", args=[txn.pk]), {"next": "/trash/"}
        )
        self.assertEqual(resp["Location"], "/trash/")


class OrderStatusTransitionTests(BaseTestCase):
    def test_completed_order_cannot_be_shipped_again(self):
        order = self.make_order(status="completed")
        self.login_staff()
        self.client.post(reverse("mark_order_shipped", args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.status, "completed")

    def test_completed_order_cannot_be_approved(self):
        order = self.make_order(status="completed")
        self.login_staff()
        self.client.post(reverse("order_approve", args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.status, "completed")

    def test_completed_order_cannot_be_rejected(self):
        order = self.make_order(status="completed")
        self.login_staff()
        self.client.post(reverse("order_reject", args=[order.pk]), {"reason": "x"})
        order.refresh_from_db()
        self.assertEqual(order.status, "completed")


class AnalyticsScopingTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.rebar = Material.objects.create(
            name="Арматура А500", unit="t", article="RB-1"
        )
        own_stage = ConstructionStage.objects.create(
            name="Own stage", warehouse=self.wh_main
        )
        foreign_stage = ConstructionStage.objects.create(
            name="Foreign stage", warehouse=self.wh_other
        )
        StageLimit.objects.create(
            stage=own_stage, material=self.rebar, planned_quantity=Decimal("10")
        )
        StageLimit.objects.create(
            stage=foreign_stage, material=self.rebar, planned_quantity=Decimal("20")
        )

    def test_foreman_sees_only_own_stages_in_rebar_report(self):
        self.login_foreman()
        resp = self.client.get(reverse("rebar_analytics"))
        self.assertEqual(resp.status_code, 200)
        stages = {row["stage"] for row in resp.context["report_data"]}
        self.assertEqual(stages, {"Own stage"})

    def test_staff_sees_all_stages_in_rebar_report(self):
        self.login_staff()
        resp = self.client.get(reverse("rebar_analytics"))
        stages = {row["stage"] for row in resp.context["report_data"]}
        self.assertEqual(stages, {"Own stage", "Foreign stage"})

    def test_project_dashboard_hides_foreign_transactions(self):
        self.add_stock(warehouse=self.wh_other, qty=7)
        self.login_foreman()
        resp = self.client.get(reverse("project_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["recent_logs"], [])
        names = {s["name"] for s in resp.context["concrete_stages"]}
        self.assertNotIn("Foreign stage", names)
