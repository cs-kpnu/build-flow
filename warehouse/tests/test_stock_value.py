"""
Вартість складу: середня ціна того, що справді лежить, і ціна в ручному приході.
"""

from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from warehouse.models import Material, OrderItem, Transaction
from warehouse.services import inventory, purchasing
from warehouse.services.pricing import refresh_material_price

from .base import BaseTestCase


class PriceCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def day(self, days_ago):
        return self.today - timedelta(days=days_ago)

    def buy(self, qty, price, days_ago=0):
        return inventory.create_incoming(
            self.mat_cement,
            self.wh_main,
            qty,
            self.staff_user,
            price=price,
            date=self.day(days_ago),
        )

    def use(self, qty, days_ago=0, **kwargs):
        self.mat_cement.refresh_from_db()
        return inventory.create_writeoff(
            self.mat_cement,
            self.wh_main,
            qty,
            self.staff_user,
            date=self.day(days_ago),
            **kwargs,
        )

    def average(self):
        self.mat_cement.refresh_from_db()
        return self.mat_cement.current_avg_price

    def assertBooksAgree(self):
        """Куплене мінус списане дорівнює вартості залишку."""
        ledger = Decimal("0")
        for t in Transaction.objects.filter(
            material=self.mat_cement, transfer_group_id__isnull=True
        ):
            sign = 1 if t.transaction_type == "IN" else -1
            ledger += sign * t.quantity * t.price
        self.assertEqual(ledger, self.mat_cement.total_stock * self.average())


class AverageOfWhatIsLeftTests(PriceCase):
    def test_used_up_batch_does_not_lower_new_price(self):
        self.buy(100, 10)
        self.use(100)
        self.buy(100, 20)
        self.assertEqual(self.average(), 20)
        self.assertBooksAgree()

    def test_partly_used_batch_weighs_only_what_is_left(self):
        self.buy(100, 10)
        self.use(50)
        self.buy(150, 30)
        self.assertEqual(self.average(), 25)
        self.assertBooksAgree()

    def test_backdated_writeoff_gets_price_of_its_day(self):
        self.buy(100, 10, days_ago=20)
        self.buy(100, 20, days_ago=5)
        self.assertEqual(self.average(), 15)
        txn = self.use(100, days_ago=10)
        self.assertEqual(txn.price, 10)
        self.assertEqual(self.average(), 20)
        self.assertBooksAgree()

    def test_backdated_writeoff_without_purchases_keeps_catalog_price(self):
        self.buy(100, None, days_ago=5)
        txn = self.use(10, days_ago=2)
        txn.refresh_from_db()
        self.assertEqual(txn.price, 50)
        self.assertEqual(self.average(), 50)

    def test_deleting_and_restoring_writeoff_recalculates(self):
        self.buy(100, 10)
        txn = self.use(100)
        self.buy(100, 20)
        inventory.soft_delete_transaction(txn)
        self.assertEqual(self.average(), 15)
        inventory.restore_transaction(Transaction.all_objects.get(pk=txn.pk))
        self.assertEqual(self.average(), 20)

    def test_loss_counts_like_writeoff(self):
        self.buy(100, 10)
        self.use(100, transaction_type="LOSS")
        self.buy(10, 20)
        self.assertEqual(self.average(), 20)

    def test_writeoffs_before_the_receipt_was_entered(self):
        """Прихід внесли пізніше, ніж списання: на дату списання залишок був мінус."""
        self.buy(50, 10)
        self.use(50, days_ago=3)
        self.buy(10, 40)
        self.assertGreater(self.average(), 0)
        self.assertLessEqual(self.average(), 40)


class LatePriceTests(PriceCase):
    def test_price_entered_later_reaches_what_was_used(self):
        Material.objects.update(current_avg_price=0)
        order = self.make_order(status="transit")
        item = order.items.get()
        OrderItem.objects.filter(pk=item.pk).update(supplier_price=None)
        inventory.process_order_receipt(order, {item.pk: 10}, self.staff_user)
        used = self.use(4)
        self.assertEqual(used.price, 0)

        purchasing.save_order_prices(order, {item.pk: (None, Decimal("12"))})
        used.refresh_from_db()
        self.assertEqual(used.price, 12)
        self.assertEqual(self.average(), 12)
        self.assertBooksAgree()

    def test_known_writeoff_price_is_not_rewritten(self):
        self.buy(100, 10)
        used = self.use(50)
        receipt = self.buy(50, 20)
        inventory.correct_transaction(
            receipt, self.staff_user, 50, self.today, price=Decimal("30")
        )
        used.refresh_from_db()
        self.assertEqual(used.price, 10)
        self.assertEqual(self.average(), 20)

    def test_unpriced_receipt_is_valued_at_average(self):
        self.buy(100, 10)
        self.buy(100, None)
        self.assertEqual(self.average(), 10)


class ManualReceiptFormTests(PriceCase):
    def setUp(self):
        super().setUp()
        self.login_staff()

    def post(self, **data):
        return self.client.post(
            reverse("add_transaction"),
            {
                "transaction_type": "IN",
                "warehouse": self.wh_main.pk,
                "material": self.mat_cement.pk,
                "quantity": "10",
                "date": self.today.isoformat(),
                **data,
            },
            follow=True,
        )

    def test_price_is_saved(self):
        self.assertContains(
            self.client.get(reverse("add_transaction"), {"type": "IN"}),
            'name="price"',
        )
        self.post(price="12.50")
        self.assertEqual(Transaction.objects.get().price, Decimal("12.50"))
        self.assertEqual(self.average(), Decimal("12.50"))

    def test_bad_price_is_refused(self):
        for price in ("-5", "abc"):
            self.post(price=price)
        self.assertFalse(Transaction.objects.exists())

    def test_empty_price_warns_only_when_nothing_is_known(self):
        text = "Ціни цього матеріалу ще немає"
        self.assertNotContains(self.post(), text)
        Material.objects.update(current_avg_price=0)
        self.assertContains(self.post(), text)

    def test_price_of_manual_receipt_can_be_corrected(self):
        self.post()
        txn = Transaction.objects.get()
        url = reverse("edit_transaction", args=[txn.pk])
        self.client.post(
            url, {"quantity": "10", "price": "7", "date": self.today.isoformat()}
        )
        txn.refresh_from_db()
        self.assertEqual(txn.price, 7)
        self.assertEqual(self.average(), 7)

    def test_price_field_only_for_own_price(self):
        self.buy(10, 5)
        used = self.use(1)
        order = self.make_order(status="transit")
        inventory.process_order_receipt(
            order, {order.items.get().pk: 10}, self.staff_user
        )
        received = Transaction.objects.get(order=order)
        for txn in (used, received):
            response = self.client.get(reverse("edit_transaction", args=[txn.pk]))
            self.assertNotContains(response, 'name="price"')
            with self.assertRaises(inventory.InvalidPriceError):
                inventory.correct_transaction(
                    txn, self.staff_user, 1, self.today, price=Decimal("99")
                )

    def test_foreman_does_not_see_price(self):
        self.login_foreman()
        response = self.client.get(reverse("add_transaction"))
        self.assertNotContains(response, 'name="price"')

    def test_stock_report_names_unpriced_rows(self):
        Material.objects.update(current_avg_price=0)
        self.post()
        response = self.client.get(reverse("stock_balance_report"))
        self.assertEqual(response.context["unpriced_count"], 1)
        self.assertContains(response, "без ціни")


class RecalculateCommandTests(PriceCase):
    def test_shows_first_and_writes_only_when_confirmed(self):
        self.buy(100, 10)
        self.use(100)
        self.buy(100, 20)
        # Так ціна лишилася від попередньої версії
        Material.objects.filter(pk=self.mat_cement.pk).update(current_avg_price=15)

        out = StringIO()
        call_command("recalculate_prices", stdout=out)
        self.assertIn("15.00 → 20.00", out.getvalue())
        self.assertIn("1500.00 → 2000.00", out.getvalue())
        self.assertEqual(self.average(), 15)

        call_command("recalculate_prices", "--confirm", stdout=StringIO())
        self.assertEqual(self.average(), 20)

    def test_catalog_price_without_purchases_stays(self):
        refresh_material_price(self.mat_brick)
        self.mat_brick.refresh_from_db()
        self.assertEqual(self.mat_brick.current_avg_price, 10)
