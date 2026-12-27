"""
Шлях прораба: кнопки ведуть туди, куди написано, форми пам'ятають вибір.
"""

import re
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from warehouse.models import Order, Transaction
from warehouse.tests.base import BaseTestCase


class ForemanFlowCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.login_foreman()


class ReceiveListTests(ForemanFlowCase):
    url = "/foreman/receive/"

    def test_home_button_opens_the_list(self):
        self.make_order(status="transit")
        resp = self.client.get(reverse("index"))
        self.assertContains(resp, reverse("foreman_receive"))
        self.assertContains(resp, "Прийняти (1)")

    def test_lists_only_orders_that_can_be_received(self):
        shown = [self.make_order(status=s) for s in ("transit", "purchasing")]
        hidden = [self.make_order(status=s) for s in ("new", "completed", "rejected")]
        hidden.append(self.make_order(warehouse=self.wh_other, status="transit"))
        resp = self.client.get(self.url)
        for order in shown:
            self.assertContains(resp, reverse("confirm_receipt", args=[order.pk]))
        for order in hidden:
            self.assertNotContains(resp, reverse("confirm_receipt", args=[order.pk]))

    def test_empty_list_explains_itself(self):
        self.assertContains(self.client.get(self.url), "немає поставок")

    def test_old_manual_incoming_link_leads_here(self):
        resp = self.client.get(reverse("add_transaction"), {"type": "IN"})
        self.assertRedirects(resp, self.url)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)


class WriteoffFormTests(ForemanFlowCase):
    url = "/transaction/add/"

    def initial_material(self, **params):
        return self.client.get(self.url, params).context["form"]["material"].value()

    def test_material_is_preselected(self):
        self.assertEqual(
            self.initial_material(material=self.mat_brick.pk), self.mat_brick.pk
        )
        self.assertEqual(self.initial_material(article="br-001"), self.mat_brick.pk)

    def test_unknown_code_is_explained(self):
        for params in ({"material": "999999"}, {"material": "x"}, {"article": "?"}):
            with self.subTest(params):
                self.assertContains(self.client.get(self.url, params), "не знайдено")

    def test_error_keeps_type_date_and_own_warehouses(self):
        self.add_stock(qty=5)
        date = (timezone.localdate() - timedelta(days=3)).isoformat()
        resp = self.client.post(
            self.url,
            {
                "transaction_type": "LOSS",
                "warehouse": self.wh_main.pk,
                "material": self.mat_cement.pk,
                "quantity": "50",
                "date": date,
            },
        )
        self.assertRegex(resp.content.decode(), r'value="LOSS"\s+checked')
        self.assertContains(resp, f'value="{date}"')
        self.assertNotContains(resp, "Other Warehouse")


class TransferTests(ForemanFlowCase):
    def setUp(self):
        super().setUp()
        self.foreman_user.profile.warehouses.add(self.wh_site)
        self.add_stock(qty=5)

    def post(self, qty):
        return self.client.post(
            reverse("create_transfer"),
            {
                "source_warehouse": self.wh_main.pk,
                "target_warehouse": self.wh_site.pk,
                "material": self.mat_cement.pk,
                "quantity": qty,
                "date": timezone.localdate().isoformat(),
            },
        )

    def test_foreman_lands_on_a_page_he_can_open(self):
        self.assertRedirects(self.post("2"), reverse("foreman_storage"))
        self.assertEqual(Transaction.objects.filter(warehouse=self.wh_site).count(), 1)

    def test_shortage_message_is_in_ukrainian(self):
        self.assertContains(self.post("7.5"), "Потрібно 7,5, є 5 kg")

    def test_form_has_no_links_closed_to_foreman(self):
        resp = self.client.get(reverse("create_transfer"))
        self.assertNotContains(resp, reverse("transfer_journal"))

    def test_menu_shows_transfer_only_with_two_warehouses(self):
        link = f'href="{reverse("create_transfer")}"'
        self.assertContains(self.client.get(reverse("index")), link)
        self.foreman_user.profile.warehouses.remove(self.wh_site)
        self.assertNotContains(self.client.get(reverse("index")), link)


class WarehouseSwitchTests(ForemanFlowCase):
    def test_home_and_profile_offer_other_warehouses(self):
        self.foreman_user.profile.warehouses.add(self.wh_site)
        link = reverse("switch_active_warehouse", args=[self.wh_site.pk])
        for page in ("index", "profile"):
            with self.subTest(page):
                self.assertContains(self.client.get(reverse(page)), link)


class OrderFormTests(ForemanFlowCase):
    def post(self, **extra):
        data = {
            "warehouse": self.wh_main.pk,
            "priority": "medium",
            "note": "",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
        }
        return self.client.post(reverse("create_order"), {**data, **extra})

    def test_only_warehouse_is_preselected(self):
        form = self.client.get(reverse("create_order")).context["form"]
        self.assertEqual(form["warehouse"].value(), self.wh_main.pk)

    def test_empty_order_is_rejected(self):
        self.assertContains(self.post(), "Додайте матеріал")
        self.assertFalse(Order.objects.exists())

    def test_note_is_enough_when_material_is_not_in_catalogue(self):
        self.assertEqual(self.post(note="Саморізи 4х70, 2 пачки").status_code, 302)

    def test_active_orders_counter_counts_all(self):
        for _ in range(6):
            self.make_order()
        resp = self.client.get(reverse("index"))
        self.assertEqual(resp.context["active_orders_count"], 6)
        self.assertRegex(resp.content.decode(), r">6</div>\s*<div[^>]*>Активних")


class QuantityDisplayTests(ForemanFlowCase):
    def test_fraction_is_not_rounded(self):
        order = self.make_order(status="transit")
        order.items.update(quantity=Decimal("2.5"))
        for url in (
            reverse("foreman_order_detail", args=[order.pk]),
            reverse("foreman_receive"),
            reverse("index"),
        ):
            with self.subTest(url):
                self.assertTrue(
                    re.search(r"2,5\b", self.client.get(url).content.decode())
                )
