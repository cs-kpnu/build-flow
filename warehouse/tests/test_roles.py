"""
Ролі Logistics і Finance: логіст лише відправляє заявки,
фінансист лише переглядає звіти. Менеджер і прораб без змін.
"""

from django.contrib.auth.models import User, Group
from django.urls import reverse

from warehouse.models import Order, Transaction
from warehouse.roles import (
    LOGISTICS_GROUP,
    FINANCE_GROUP,
    can_ship,
    can_view_reports,
    is_logistics,
    is_finance,
)
from warehouse.tests.base import BaseTestCase


class RolesTestBase(BaseTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.logistics_user = User.objects.create_user(
            username="logist", password="pass"
        )
        cls.logistics_user.groups.add(Group.objects.create(name=LOGISTICS_GROUP))
        cls.finance_user = User.objects.create_user(username="finance", password="pass")
        cls.finance_user.groups.add(Group.objects.create(name=FINANCE_GROUP))

    def make_order(self, status="purchasing", warehouse=None):
        return Order.objects.create(
            warehouse=warehouse or self.wh_main,
            created_by=self.foreman_user,
            status=status,
        )


class RoleHelpersTest(RolesTestBase):
    def test_helpers(self):
        self.assertTrue(is_logistics(self.logistics_user))
        self.assertTrue(can_ship(self.logistics_user))
        self.assertFalse(can_view_reports(self.logistics_user))

        self.assertTrue(is_finance(self.finance_user))
        self.assertTrue(can_view_reports(self.finance_user))
        self.assertFalse(can_ship(self.finance_user))

        self.assertTrue(can_ship(self.staff_user))
        self.assertTrue(can_view_reports(self.staff_user))
        self.assertFalse(can_ship(self.foreman_user))
        self.assertFalse(can_view_reports(self.foreman_user))


class LogisticsRoleTest(RolesTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.logistics_user)

    def test_home_redirects_to_monitor(self):
        resp = self.client.get(reverse("home"))
        self.assertRedirects(
            resp, reverse("logistics_monitor"), fetch_redirect_response=False
        )

    def test_monitor_opens(self):
        self.make_order()
        resp = self.client.get(reverse("logistics_monitor"))
        self.assertEqual(resp.status_code, 200)

    def test_can_ship_purchasing_order(self):
        order = self.make_order()
        resp = self.client.post(
            reverse("mark_order_shipped", args=[order.pk]),
            {"driver_phone": "0000000000", "vehicle_number": "AA0000AA"},
        )
        self.assertEqual(resp.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "transit")

    def test_cannot_ship_new_order(self):
        order = self.make_order(status="new")
        self.client.post(reverse("mark_order_shipped", args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.status, "new")

    def test_can_print_order(self):
        order = self.make_order(warehouse=self.wh_other)
        resp = self.client.get(reverse("print_order_pdf", args=[order.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_no_manager_rights(self):
        order = self.make_order(status="new")
        resp = self.client.post(reverse("order_approve", args=[order.pk]))
        self.assertNotEqual(resp.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, "new")
        self.assertEqual(self.client.get(reverse("manager_dashboard")).status_code, 403)

    def test_no_reports(self):
        self.assertEqual(self.client.get(reverse("reports_dashboard")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("objects_comparison")).status_code, 403
        )

    def test_menu_shows_logistics_only(self):
        resp = self.client.get(reverse("logistics_monitor"))
        self.assertContains(resp, reverse("logistics_monitor"))
        self.assertNotContains(resp, f'href="{reverse("reports_dashboard")}"')


class FinanceRoleTest(RolesTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.finance_user)

    def test_home_redirects_to_reports(self):
        resp = self.client.get(reverse("home"))
        self.assertRedirects(
            resp, reverse("reports_dashboard"), fetch_redirect_response=False
        )

    def test_reports_open(self):
        for name in (
            "reports_dashboard",
            "financial_report",
            "period_report",
            "stock_balance_report",
            "procurement_journal",
            "writeoff_report",
            "objects_comparison",
            "problem_areas",
            "suppliers_rating",
            "rebar_analytics",
            "concrete_analytics",
            "mechanisms_analytics",
        ):
            with self.subTest(report=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_sees_all_warehouses_in_comparison(self):
        resp = self.client.get(reverse("objects_comparison"))
        for wh in (self.wh_main, self.wh_site, self.wh_other):
            self.assertContains(resp, wh.name)

    def test_audit_log_stays_manager_only(self):
        resp = self.client.get(reverse("global_audit_log"))
        self.assertNotEqual(resp.status_code, 200)

    def test_no_logistics(self):
        self.assertEqual(self.client.get(reverse("logistics_monitor")).status_code, 403)
        order = self.make_order()
        self.client.post(reverse("mark_order_shipped", args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.status, "purchasing")

    def test_no_manager_rights(self):
        order = self.make_order(status="new")
        self.client.post(reverse("order_approve", args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.status, "new")
        self.assertEqual(self.client.get(reverse("manager_dashboard")).status_code, 403)

    def test_cannot_add_transaction_to_any_warehouse(self):
        resp = self.client.post(
            reverse("add_transaction"),
            {
                "transaction_type": "IN",
                "warehouse": self.wh_main.pk,
                "material": self.mat_cement.pk,
                "quantity": "5",
                "price": "10",
            },
        )
        self.assertNotEqual(resp.status_code, 500)
        self.assertFalse(Transaction.objects.filter(warehouse=self.wh_main).exists())


class ExistingRolesUnchangedTest(RolesTestBase):
    def test_foreman(self):
        self.login_foreman()
        self.assertRedirects(
            self.client.get(reverse("home")),
            reverse("index"),
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.get(reverse("logistics_monitor")).status_code, 403)
        self.assertEqual(self.client.get(reverse("reports_dashboard")).status_code, 403)

    def test_manager(self):
        self.login_staff()
        self.assertRedirects(
            self.client.get(reverse("home")),
            reverse("manager_dashboard"),
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.get(reverse("logistics_monitor")).status_code, 200)
        self.assertEqual(self.client.get(reverse("reports_dashboard")).status_code, 200)
