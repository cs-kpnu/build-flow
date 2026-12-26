"""
Прийом поставки: частинами, відмова, повторне надсилання форми, формат кількості.
"""

from decimal import Decimal

from django.urls import reverse

from warehouse.models import Transaction
from warehouse.tests.base import BaseTestCase


class ReceiptFlowTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order(status="transit")  # 10 кг цементу
        self.item = self.order.items.get()
        self.url = reverse("confirm_receipt", args=[self.order.pk])
        self.login_foreman()

    def receive(self, qty, before="0", **extra):
        return self.client.post(
            self.url,
            {f"item_qty_{self.item.pk}": qty, "received_before": before, **extra},
        )

    def assert_order(self, status, received, stock):
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.order.status, status)
        self.assertEqual(self.item.quantity_fact, Decimal(received))
        self.assertEqual(self.mat_cement.total_stock, Decimal(stock))

    # ── Кількість у полі ──────────────────────────────────────────────────────
    def test_quantity_is_prefilled_in_a_format_number_inputs_accept(self):
        """Кому в type=number браузер не розуміє й показує порожнє поле."""
        self.assertContains(self.client.get(self.url), 'value="10.000"')

    def test_comma_quantity_is_accepted(self):
        self.receive("2,5")
        self.assert_order("transit", "2.5", "2.5")

    def test_invalid_quantity_is_an_error_not_a_silent_skip(self):
        for bad in ("abc", "-3", "NaN"):
            with self.subTest(bad):
                resp = self.receive(bad)
                self.assertContains(resp, "Некоректна кількість")
                self.assert_order("transit", "0", "0")

    # ── Частинами ─────────────────────────────────────────────────────────────
    def test_partial_receipt_keeps_order_open(self):
        self.receive("4")
        self.assert_order("transit", "4", "4")
        self.assertContains(self.client.get(self.url), 'value="6.000"')

    def test_rest_of_delivery_completes_order(self):
        self.receive("4")
        self.receive("6", before="4.000")
        self.assert_order("completed", "10", "10")
        self.assertEqual(Transaction.objects.filter(order=self.order).count(), 2)

    def test_partial_receipt_can_close_order(self):
        self.receive("4", close_order="1")
        self.assert_order("completed", "4", "4")

    def test_rest_can_be_closed_without_new_goods(self):
        self.receive("4")
        self.receive("0", before="4", close_order="1")
        self.assert_order("completed", "4", "4")

    def test_untouched_order_cannot_be_closed_empty(self):
        self.receive("0", close_order="1")
        self.assert_order("transit", "0", "0")

    def test_same_form_sent_twice_is_counted_once(self):
        self.receive("4")
        resp = self.receive("4")
        self.assertRedirects(resp, self.url)
        self.assert_order("transit", "4", "4")

    def test_receipt_moves_updated_at(self):
        before = self.order.updated_at
        self.receive("10")
        self.order.refresh_from_db()
        self.assertGreater(self.order.updated_at, before)

    # ── Відмова ───────────────────────────────────────────────────────────────
    def test_refused_delivery_adds_nothing_to_stock(self):
        self.receive("10", refuse_delivery="1", comment="Мокрі мішки")
        self.assert_order("rejected", "0", "0")
        self.assertIn("Мокрі мішки", self.order.comments.get().text)

    def test_refusing_the_rest_keeps_what_was_received(self):
        self.receive("4")
        self.receive("6", before="4", refuse_delivery="1")
        self.assert_order("completed", "4", "4")

    def test_refused_order_cannot_be_received(self):
        self.receive("10", refuse_delivery="1")
        self.receive("10")
        self.assert_order("rejected", "0", "0")

    def test_manager_cannot_reject_partly_received_order(self):
        self.receive("4")
        self.login_staff()
        self.client.post(reverse("order_reject", args=[self.order.pk]))
        self.assert_order("transit", "4", "4")


class StockHintContractTests(BaseTestCase):
    """
    stock_ajax.js читає items[].material_id, qty та unit. Коли сервер і скрипт
    розійшлися у форматі, форма списання завжди писала «Немає на складі».
    """

    def test_stock_endpoint_returns_fields_the_form_reads(self):
        self.add_stock(qty=25)
        self.login_foreman()
        data = self.client.get(
            reverse("ajax_warehouse_stock", args=[self.wh_main.pk])
        ).json()
        self.assertEqual(
            data["items"],
            [
                {
                    "material_id": self.mat_cement.pk,
                    "name": "Cement",
                    "unit": "kg",
                    "qty": "25.000",
                }
            ],
        )
