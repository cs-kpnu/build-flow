"""
Сповіщення про нову заявку й коментарі, лічильник у меню, критичні залишки.
"""

from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from warehouse.models import Material, Order, OrderItem
from warehouse.services import inventory, notifications

from warehouse.views.utils import low_stock_by_warehouse

from .base import BaseTestCase


@override_settings(
    NOTIFICATIONS_ASYNC=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    TELEGRAM_BOT_TOKEN="test-token",
)
class NewOrderAlertTests(BaseTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for user in (cls.staff_user, cls.foreman_user, cls.other_user):
            user.email = f"{user.username}@example.com"
            user.save()

    def create_order(self, **extra):
        data = {
            "warehouse": self.wh_main.pk,
            "priority": "medium",
            "items-TOTAL_FORMS": 1,
            "items-INITIAL_FORMS": 0,
            "items-0-material": self.mat_cement.pk,
            "items-0-quantity": "2.5",
            **extra,
        }
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(reverse("create_order"), data)
        self.assertEqual(resp.status_code, 302)
        return Order.objects.latest("pk")

    def recipients(self):
        return sorted(address for m in mail.outbox for address in m.to)

    def test_managers_learn_about_a_new_order(self):
        self.login_foreman()
        order = self.create_order(priority="critical", note="До обіду")
        # Прораб і сторонній користувач листа не отримують
        self.assertEqual(self.recipients(), ["admin@test.com", "manager@example.com"])
        message = mail.outbox[0]
        self.assertIn("Термінова", message.subject)
        self.assertIn("Cement: 2,5 kg", message.body)
        self.assertIn("До обіду", message.body)
        self.assertIn(reverse("manager_order_detail", args=[order.pk]), message.body)

    def test_only_responsible_manager_is_notified_when_set(self):
        self.wh_main.responsible_user = self.staff_user
        self.wh_main.save()
        self.login_foreman()
        self.create_order()
        self.assertEqual(self.recipients(), ["manager@example.com"])

    def test_managers_are_notified_when_responsible_is_not_a_manager(self):
        self.wh_main.responsible_user = self.foreman_user
        self.wh_main.save()
        self.login_foreman()
        self.create_order()
        self.assertEqual(self.recipients(), ["admin@test.com", "manager@example.com"])

    def test_manager_is_not_notified_about_own_order(self):
        self.login_staff()
        self.create_order()
        self.assertEqual(self.recipients(), ["admin@test.com"])

    def test_dismissed_manager_gets_nothing(self):
        User.objects.filter(pk=self.staff_user.pk).update(is_active=False)
        self.login_foreman()
        self.create_order()
        self.assertEqual(self.recipients(), ["admin@test.com"])

    def test_telegram_message_is_escaped(self):
        self.staff_user.profile.telegram_chat_id = "42"
        self.staff_user.profile.save()
        self.login_foreman()
        with mock.patch.object(notifications.requests, "post") as post:
            self.create_order(note="<b>x</b>")
        text = post.call_args.kwargs["json"]["text"]
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)

    def test_order_is_saved_even_if_notification_breaks(self):
        self.login_foreman()
        with (
            mock.patch.object(
                notifications, "_messages_for", side_effect=RuntimeError("boom")
            ),
            self.assertLogs("warehouse", "ERROR"),
        ):
            order = self.create_order()
        self.assertEqual(order.items.count(), 1)

    def test_long_order_is_shortened(self):
        order = self.make_order()
        for _ in range(11):
            OrderItem.objects.create(
                order=order, material=self.mat_brick, quantity=Decimal("1")
            )
        with self.captureOnCommitCallbacks(execute=True):
            notifications.notify_new_order(order)
        self.assertIn("і ще 2", mail.outbox[0].body)

    def test_comment_goes_to_the_other_side(self):
        order = self.make_order()
        self.login_foreman()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("foreman_order_detail", args=[order.pk]),
                {"comment_text": "Де решта?"},
            )
        self.assertEqual(self.recipients(), ["admin@test.com", "manager@example.com"])
        self.assertIn("Де решта?", mail.outbox[0].body)

        mail.outbox.clear()
        self.login_staff()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("manager_order_detail", args=[order.pk]),
                {"add_comment": "1", "text": "Завтра"},
            )
        self.assertEqual(self.recipients(), ["foreman@example.com"])
        url = reverse("foreman_order_detail", args=[order.pk])
        self.assertIn(url, mail.outbox[0].body)

    def test_menu_counts_new_orders_for_managers_only(self):
        self.make_order()
        self.make_order(status="approved")
        self.login_staff()
        resp = self.client.get(reverse("order_list"))
        self.assertEqual(resp.context["new_orders_count"], 1)
        self.login_foreman()
        resp = self.client.get(reverse("order_list"))
        self.assertEqual(resp.context["new_orders_count"], 0)

    def test_dashboard_starts_with_urgent_new_orders(self):
        urgent = self.make_order()
        Order.objects.filter(pk=urgent.pk).update(priority="critical")
        plain = self.make_order()
        done = self.make_order(status="completed")
        self.login_staff()
        orders = self.client.get(reverse("manager_dashboard")).context["recent_orders"]
        self.assertEqual(list(orders), [urgent, plain, done])


class LowStockTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        Material.objects.update(min_limit=Decimal("10"))

    def names(self):
        items = low_stock_by_warehouse([self.wh_main, self.wh_site])
        return [(i["material"].name, i["warehouse"].name) for i in items]

    def test_enough_stock_is_not_critical(self):
        self.add_stock(qty=11)
        self.assertEqual(self.names(), [])

    def test_stock_at_minimum_and_finished_stock_are_critical(self):
        self.add_stock(qty=10)
        self.add_stock(material=self.mat_brick, qty=5)
        inventory.create_writeoff(self.mat_brick, self.wh_main, 5, self.staff_user)
        self.assertEqual(
            self.names(),
            [("Brick", self.wh_main.name), ("Cement", self.wh_main.name)],
        )

    def test_full_warehouse_does_not_hide_empty_site(self):
        self.add_stock(qty=500)
        inventory.create_transfer(
            self.staff_user, self.mat_cement, self.wh_main, self.wh_site, 4
        )
        self.assertEqual(self.names(), [("Cement", self.wh_site.name)])
        (item,) = low_stock_by_warehouse([self.wh_main, self.wh_site])
        self.assertEqual((item["quantity"], item["elsewhere"]), (4, 496))

    def test_deleted_receipt_is_not_counted(self):
        self.add_stock(qty=5)
        inventory.soft_delete_transaction(self.add_stock(qty=50))
        (item,) = low_stock_by_warehouse([self.wh_main])
        self.assertEqual(item["quantity"], Decimal("5"))

    def test_material_never_stocked_is_not_listed(self):
        self.assertEqual(self.names(), [])

    def test_dashboard_list_and_report_agree(self):
        self.add_stock(qty=3)
        inventory.create_writeoff(self.mat_cement, self.wh_main, 3, self.staff_user)
        self.login_staff()
        resp = self.client.get(reverse("manager_dashboard"))
        self.assertEqual(resp.context["low_stock_count"], 1)
        resp = self.client.get(reverse("project_dashboard"))
        self.assertEqual(len(resp.context["critical_items"]), 1)
        self.add_stock(material=self.mat_brick, qty=50)
        resp = self.client.get(reverse("stock_balance_report"), {"low": "1"})
        self.assertEqual(
            [(r["material"], r["status"]) for r in resp.context["report_data"]],
            [("Cement", "critical")],
        )
