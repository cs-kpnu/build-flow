"""
Ціни й постачальники в заявці: введення, вплив на прийом і вже проведені приходи,
розділення заявки між постачальниками.
"""

from decimal import Decimal

from django.urls import reverse

from warehouse.models import (
    AuditLog,
    Order,
    OrderItem,
    Supplier,
    SupplierPrice,
    Transaction,
)
from warehouse.services import inventory

from .base import BaseTestCase


class PricesTestCase(BaseTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.alpha = Supplier.objects.create(name="Альфа")
        cls.beta = Supplier.objects.create(name="Бета")

    def setUp(self):
        super().setUp()
        self.login_staff()
        self.order = Order.objects.create(
            warehouse=self.wh_main, status="approved", created_by=self.foreman_user
        )
        self.cement = self.add_item(self.mat_cement, 10)
        self.brick = self.add_item(self.mat_brick, 100)

    def add_item(self, material, quantity, order=None):
        return OrderItem.objects.create(
            order=order or self.order, material=material, quantity=Decimal(quantity)
        )

    def receive(self, quantities, **kwargs):
        inventory.process_order_receipt(
            self.order, quantities, self.staff_user, **kwargs
        )
        self.order.refresh_from_db()

    def save_prices(self, rows, **extra):
        """rows: {item: (постачальник, ціна)}"""
        data = dict(extra)
        for item, (supplier, price) in rows.items():
            data[f"supplier_{item.pk}"] = getattr(supplier, "pk", supplier)
            data[f"price_{item.pk}"] = price
        return self.client.post(reverse("order_prices", args=[self.order.pk]), data)

    def receipt_prices(self, material=None):
        return sorted(
            Transaction.objects.filter(
                order=self.order, material=material or self.mat_cement
            ).values_list("price", flat=True)
        )


class SavePricesTests(PricesTestCase):
    def test_saves_supplier_and_price_with_comma(self):
        resp = self.save_prices({self.cement: (self.alpha, "1 052,50")})
        self.assertRedirects(
            resp, reverse("manager_order_detail", args=[self.order.pk])
        )
        self.cement.refresh_from_db()
        self.assertEqual(self.cement.supplier, self.alpha)
        self.assertEqual(self.cement.supplier_price, Decimal("1052.50"))
        self.assertTrue(AuditLog.objects.filter(action_type="UPDATE").exists())

    def test_receipt_uses_entered_price(self):
        self.save_prices({self.cement: (self.alpha, "60")})
        self.receive({self.cement.pk: 10, self.brick.pk: 100})
        self.assertEqual(self.receipt_prices(), [Decimal("60.00")])
        self.mat_cement.refresh_from_db()
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("60.00"))

    def test_bad_price_keeps_entered_values_and_saves_nothing(self):
        for bad in ("абв", "-5", "0", "NaN", "1e20", "0,001"):
            with self.subTest(bad):
                resp = self.save_prices(
                    {self.cement: (self.alpha, "77,70"), self.brick: ("", bad)}
                )
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "77,70")
                # Сторінка відкрита за адресою цін, а коментар має піти в заявку
                detail = reverse("manager_order_detail", args=[self.order.pk])
                self.assertContains(resp, f'action="{detail}"')
                self.cement.refresh_from_db()
                self.assertIsNone(self.cement.supplier_price)

    def test_new_supplier_is_created_once(self):
        self.save_prices(
            {self.cement: ("new:Гамма", "5"), self.brick: ("new: гамма ", "6")}
        )
        self.assertEqual(Supplier.objects.filter(name__iexact="гамма").count(), 1)

    def test_new_supplier_is_not_left_behind_after_error(self):
        self.save_prices({self.cement: ("new:Гамма", "5"), self.brick: ("", "x")})
        self.assertFalse(Supplier.objects.filter(name="Гамма").exists())

    def test_unknown_supplier_is_an_error(self):
        resp = self.save_prices({self.cement: ("99999", "5")})
        self.assertEqual(resp.status_code, 200)
        self.cement.refresh_from_db()
        self.assertIsNone(self.cement.supplier_price)

    def test_price_list_updates_only_when_asked(self):
        self.save_prices({self.cement: (self.alpha, "5")})
        self.assertFalse(SupplierPrice.objects.exists())
        self.save_prices({self.cement: (self.alpha, "6")}, remember_prices="1")
        self.assertEqual(SupplierPrice.objects.get().price, Decimal("6.00"))

    def test_foreman_cannot_set_or_see_prices(self):
        self.login_foreman()
        resp = self.save_prices({self.cement: (self.alpha, "5")})
        self.assertEqual(resp.status_code, 403)

    def test_transfer_and_rejected_orders_have_no_prices(self):
        for changes in ({"source_warehouse": self.wh_site}, {"status": "rejected"}):
            with self.subTest(changes):
                order = Order.objects.create(
                    **{"warehouse": self.wh_main, "status": "approved", **changes}
                )
                item = self.add_item(self.mat_cement, 1, order)
                url = reverse("manager_order_detail", args=[order.pk])
                self.assertNotContains(self.client.get(url), "pricesForm")
                self.client.post(
                    reverse("order_prices", args=[order.pk]),
                    {f"supplier_{item.pk}": "", f"price_{item.pk}": "5"},
                )
                item.refresh_from_db()
                self.assertIsNone(item.supplier_price)

    def test_changing_material_drops_price_of_the_old_one(self):
        self.save_prices({self.cement: (self.alpha, "5"), self.brick: (self.beta, "6")})
        data = {
            "warehouse": self.wh_main.pk,
            "priority": "medium",
            "items-TOTAL_FORMS": 2,
            "items-INITIAL_FORMS": 2,
            "items-0-id": self.cement.pk,
            "items-0-material": self.mat_brick.pk,
            "items-0-quantity": "10",
            "items-1-id": self.brick.pk,
            "items-1-material": self.mat_brick.pk,
            "items-1-quantity": "50",
        }
        self.client.post(reverse("edit_order", args=[self.order.pk]), data)
        self.cement.refresh_from_db()
        self.brick.refresh_from_db()
        self.assertEqual(self.cement.material, self.mat_brick)
        self.assertIsNone(self.cement.supplier_price)
        self.assertIsNone(self.cement.supplier)
        self.assertEqual(self.brick.quantity, Decimal("50"))
        self.assertEqual(self.brick.supplier_price, Decimal("6.00"))


class PriceAfterReceiptTests(PricesTestCase):
    def receive_all(self):
        self.receive({self.cement.pk: 10, self.brick.pk: 100})

    def test_price_reaches_receipt_recorded_at_zero(self):
        self.receive_all()
        self.assertEqual(self.receipt_prices(), [Decimal("0.00")])
        self.save_prices({self.cement: (self.alpha, "64")})
        self.assertEqual(self.receipt_prices(), [Decimal("64.00")])
        self.assertEqual(self.receipt_prices(self.mat_brick), [Decimal("0.00")])
        self.mat_cement.refresh_from_db()
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("64.00"))

    def test_price_set_in_admin_reaches_receipt_on_save(self):
        """Ціна в позиції вже є, а прихід лишився по 0: збереження форми це виправляє."""
        self.receive_all()
        OrderItem.objects.filter(pk=self.cement.pk).update(supplier_price=Decimal("7"))
        self.save_prices({self.cement: ("", "7,00")})
        self.assertEqual(self.receipt_prices(), [Decimal("7.00")])

    def test_correction_in_closed_order_changes_receipt(self):
        self.save_prices({self.cement: (self.alpha, "640")})
        self.receive_all()
        self.save_prices({self.cement: (self.alpha, "64")})
        self.assertEqual(self.receipt_prices(), [Decimal("64.00")])

    def test_new_price_in_open_order_keeps_what_was_received(self):
        self.save_prices({self.cement: (self.alpha, "50")})
        self.receive({self.cement.pk: 4})
        self.save_prices({self.cement: (self.alpha, "55")})
        self.receive({self.cement.pk: 6, self.brick.pk: 100})
        self.assertEqual(self.receipt_prices(), [Decimal("50.00"), Decimal("55.00")])

    def test_other_receipts_of_the_material_are_untouched(self):
        manual = self.add_stock(qty=5)
        self.receive_all()
        self.save_prices({self.cement: (self.alpha, "64")})
        manual.refresh_from_db()
        self.assertEqual(manual.price, Decimal("0.00"))

    def test_same_material_twice_keeps_the_total(self):
        second = self.add_item(self.mat_cement, 30)
        self.receive({self.cement.pk: 10, second.pk: 30, self.brick.pk: 100})
        self.save_prices({self.cement: ("", "40"), second: ("", "")})
        self.assertEqual(self.receipt_prices(), [Decimal("0.00")] * 2)
        self.save_prices({self.cement: ("", "40"), second: ("", "60")})
        # 10 * 40 + 30 * 60 = 40 * 55
        self.assertEqual(self.receipt_prices(), [Decimal("55.00")] * 2)

    def test_price_of_received_goods_cannot_be_cleared(self):
        self.save_prices({self.cement: (self.alpha, "64")})
        self.receive_all()
        resp = self.save_prices({self.cement: (self.alpha, "")})
        self.assertContains(resp, "але не прибрати")
        self.assertEqual(self.receipt_prices(), [Decimal("64.00")])

    def test_manager_sees_orders_received_without_price(self):
        self.receive_all()
        other = self.make_order(status="completed")
        dashboard = self.client.get(reverse("manager_dashboard"))
        self.assertEqual(dashboard.context["unpriced_orders"], 1)
        url = reverse("order_list") + "?no_price=1"
        orders = list(self.client.get(url).context["orders"])
        self.assertEqual(orders, [self.order])
        self.assertNotIn(other, orders)
        self.save_prices({self.cement: ("", "1"), self.brick: ("", "2")})
        self.assertEqual(list(self.client.get(url).context["orders"]), [])

    def test_savings_report_ignores_receipts_without_price(self):
        self.receive_all()
        resp = self.client.get(reverse("financial_report"))
        self.assertEqual(resp.context["total_saved"], Decimal("0.00"))
        self.assertEqual(resp.context["unpriced_count"], 2)


class DeletedAuthorTests(PricesTestCase):
    def test_pages_open_when_order_author_was_deleted(self):
        Order.objects.filter(pk=self.order.pk).update(
            created_by=None, status="purchasing"
        )
        for url in (
            reverse("manager_order_detail", args=[self.order.pk]),
            reverse("logistics_monitor"),
            reverse("manager_dashboard"),
        ):
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 200)
        Order.objects.filter(pk=self.order.pk).update(status="completed")
        resp = self.client.get(reverse("procurement_journal"))
        self.assertEqual(resp.status_code, 200)


class SplitTests(PricesTestCase):
    def split(self, choices):
        return self.client.post(
            reverse("split_order", args=[self.order.pk]),
            {f"item_{item.pk}": value for item, value in choices.items()},
        )

    def test_item_moves_to_a_new_order_with_supplier_and_price(self):
        SupplierPrice.objects.create(
            supplier=self.beta, material=self.mat_brick, price=Decimal("9.90")
        )
        Order.objects.filter(pk=self.order.pk).update(note="Терміново")
        resp = self.split({self.cement: "original", self.brick: f"sup_{self.beta.pk}"})
        self.assertRedirects(
            resp, reverse("manager_order_detail", args=[self.order.pk])
        )
        new = Order.objects.exclude(pk=self.order.pk).get()
        self.brick.refresh_from_db()
        self.assertEqual(self.brick.order, new)
        self.assertEqual(self.brick.supplier, self.beta)
        self.assertEqual(self.brick.supplier_price, Decimal("9.90"))
        self.assertEqual(
            (new.status, new.created_by, new.warehouse, new.note),
            ("approved", self.foreman_user, self.wh_main, "Терміново"),
        )
        self.assertEqual(self.order.items.get(), self.cement)

    def test_suppliers_for_all_items_keep_the_original_open(self):
        self.split(
            {
                self.cement: f"sup_{self.alpha.pk}",
                self.brick: f"sup_{self.beta.pk}",
            }
        )
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "approved")
        self.assertEqual(self.order.items.get().supplier, self.alpha)
        self.assertEqual(Order.objects.count(), 2)

    def test_one_supplier_for_everything_does_not_split(self):
        self.split({i: f"sup_{self.alpha.pk}" for i in (self.cement, self.brick)})
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(self.order.items.filter(supplier=self.alpha).count(), 2)

    def test_entered_price_survives_for_the_same_supplier_only(self):
        self.save_prices(
            {self.cement: (self.alpha, "5"), self.brick: (self.alpha, "6")}
        )
        self.split(
            {self.cement: f"sup_{self.alpha.pk}", self.brick: f"sup_{self.beta.pk}"}
        )
        self.cement.refresh_from_db()
        self.brick.refresh_from_db()
        self.assertEqual(self.cement.supplier_price, Decimal("5.00"))
        self.assertIsNone(self.brick.supplier_price)

    def test_received_or_shipped_order_is_not_split(self):
        self.receive({self.cement.pk: 1})
        self.split({self.brick: f"sup_{self.beta.pk}"})
        self.assertEqual(Order.objects.count(), 1)
        Order.objects.filter(pk=self.order.pk).update(status="transit")
        resp = self.client.get(reverse("split_order", args=[self.order.pk]))
        self.assertEqual(resp.status_code, 302)

    def test_supplier_is_shown_on_documents(self):
        self.split({self.brick: f"sup_{self.beta.pk}"})
        new = Order.objects.exclude(pk=self.order.pk).get()
        resp = self.client.get(reverse("print_order_pdf", args=[new.pk]))
        self.assertContains(resp, "Бета")
        Order.objects.filter(pk=new.pk).update(status="purchasing")
        self.assertContains(self.client.get(reverse("logistics_monitor")), "Бета")

    def test_journal_shows_all_suppliers_and_the_total(self):
        self.save_prices({self.cement: (self.alpha, "5"), self.brick: (self.beta, "6")})
        self.receive({self.cement.pk: 10, self.brick.pk: 90}, close_order=True)
        resp = self.client.get(reverse("procurement_journal"))
        self.assertContains(resp, "Альфа, Бета")
        self.assertEqual(resp.context["orders"][0].purchase_total, Decimal("590.00"))
