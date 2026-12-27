"""
Виправлення помилок: прийом, списання, переміщення й заявка після часткового прийому.
"""

from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from warehouse.models import AuditLog, Order, OrderItem, Transaction
from warehouse.services import inventory
from warehouse.tests.base import BaseTestCase
from warehouse.views.utils import get_warehouse_balance


class CorrectionCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.login_staff()

    def receive(self, order, *quantities, close=False):
        """Приймає позиції заявки по черзі: receive(order, 10) або receive(order, 10, 5)."""
        items = order.items.order_by("pk")
        inventory.process_order_receipt(
            order,
            {item.pk: qty for item, qty in zip(items, quantities, strict=True)},
            self.foreman_user,
            close_order=close,
        )
        order.refresh_from_db()

    def stock(self, material=None, warehouse=None):
        balance = get_warehouse_balance(warehouse or self.wh_main)
        return balance.get(material or self.mat_cement, Decimal("0"))

    def correct(self, txn, quantity, **extra):
        return self.client.post(
            reverse("edit_transaction", args=[txn.pk]),
            {"quantity": quantity, "date": txn.date.isoformat(), **extra},
        )

    def delete(self, txn):
        return self.client.post(reverse("delete_transaction", args=[txn.pk]))

    def restore(self, txn):
        return self.client.post(reverse("restore_transaction", args=[txn.pk]))

    def assertReceived(self, order, *quantities):
        self.assertEqual(
            list(order.items.order_by("pk").values_list("quantity_fact", flat=True)),
            [Decimal(q) for q in quantities],
        )

    def assertStatus(self, order, status):
        order.refresh_from_db()
        self.assertEqual(order.status, status)


class ReceiptCorrectionTests(CorrectionCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order(status="transit")  # 10 кг цементу
        self.receive(self.order, 100)
        self.txn = Transaction.objects.get(order=self.order)

    def test_extra_zero_is_fixed_everywhere(self):
        self.correct(self.txn, "10", reason="зайвий {нуль}")
        self.assertEqual(self.stock(), 10)
        self.assertReceived(self.order, 10)
        self.assertStatus(self.order, "completed")
        comment = self.order.comments.get()
        self.assertIn("було 100", comment.text)
        self.assertIn("зайвий {нуль}", comment.text)
        log = AuditLog.objects.filter(action_type="UPDATE").first()
        self.assertEqual(log.changed_fields["quantity"]["old"], "100")
        self.assertEqual(log.changed_fields["quantity"]["new"], "10")

    def test_order_waits_for_the_rest_after_lowering(self):
        self.correct(self.txn, "8")
        self.assertReceived(self.order, 8)
        self.assertStatus(self.order, "transit")
        self.receive(self.order, 2)
        self.assertStatus(self.order, "completed")
        self.assertEqual(self.stock(), 10)

    def test_deleted_receipt_can_be_received_again(self):
        self.delete(self.txn)
        self.assertReceived(self.order, 0)
        self.assertStatus(self.order, "transit")
        self.receive(self.order, 10)
        self.assertStatus(self.order, "completed")
        self.assertEqual(self.stock(), 10)

    def test_restored_receipt_counts_in_the_order_again(self):
        self.delete(self.txn)
        self.restore(self.txn)
        self.assertReceived(self.order, 100)
        self.assertStatus(self.order, "completed")
        self.assertEqual(self.stock(), 100)

    def test_receipt_trashed_before_this_fix_is_not_counted_twice(self):
        # Раніше кошик не змінював заявку: прийняте лишалося 100
        Transaction.objects.filter(pk=self.txn.pk).update(is_deleted=True)
        self.restore(self.txn)
        self.assertReceived(self.order, 100)

    def test_spent_receipt_cannot_go_below_what_is_used(self):
        inventory.create_writeoff(self.mat_cement, self.wh_main, 30, self.staff_user)
        resp = self.correct(self.txn, "10")
        self.assertContains(resp, "Спершу виправте ті операції")
        self.assertContains(resp, "Записано 100")
        self.assertReceived(self.order, 100)
        self.correct(self.txn, "30")
        self.assertEqual(self.stock(), 0)

    def test_closed_short_order_stays_closed(self):
        order = self.make_order(status="transit")
        self.receive(order, 8, close=True)
        self.correct(Transaction.objects.get(order=order), "6")
        self.assertReceived(order, 6)
        self.assertStatus(order, "completed")

    def test_average_price_follows_the_correction(self):
        self.add_stock(qty=10, price=100)
        self.correct(self.txn, "10")
        self.mat_cement.refresh_from_db()
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("76.00"))

    def test_only_manager_can_correct(self):
        self.login_foreman()
        self.assertEqual(self.correct(self.txn, "10").status_code, 403)
        self.assertReceived(self.order, 100)

    def test_bad_quantity_is_refused(self):
        for value in ("0", "-5", "", "abc"):
            with self.subTest(value=value):
                self.assertEqual(self.correct(self.txn, value).status_code, 200)
                self.assertReceived(self.order, 100)


class RepeatedMaterialTests(CorrectionCase):
    def test_received_is_spread_between_two_lines(self):
        order = self.make_order(status="transit")
        OrderItem.objects.create(order=order, material=self.mat_cement, quantity=5)
        self.receive(order, 10, 50)
        wrong = Transaction.objects.get(order=order, quantity=50)
        self.correct(wrong, "5")
        self.assertReceived(order, 10, 5)
        self.assertStatus(order, "completed")
        self.correct(wrong, "3")
        self.assertReceived(order, 10, 3)
        self.assertStatus(order, "transit")
        self.correct(wrong, "7")
        self.assertReceived(order, 10, 7)


class TransferCorrectionTests(CorrectionCase):
    def setUp(self):
        super().setUp()
        self.add_stock(qty=200)

    def test_both_halves_change(self):
        inventory.create_transfer(
            self.staff_user, self.mat_cement, self.wh_main, self.wh_site, 100
        )
        for kind, quantity in (("IN", 10), ("OUT", 25)):
            self.correct(
                Transaction.objects.get(
                    transaction_type=kind, transfer_group_id__isnull=False
                ),
                str(quantity),
            )
            self.assertEqual(self.stock(), 200 - quantity)
            self.assertEqual(self.stock(warehouse=self.wh_site), quantity)

    def test_source_must_have_enough(self):
        inventory.create_transfer(
            self.staff_user, self.mat_cement, self.wh_main, self.wh_site, 100
        )
        half = Transaction.objects.get(warehouse=self.wh_site)
        self.assertContains(self.correct(half, "201"), "забракне товару")
        self.assertEqual(self.stock(warehouse=self.wh_site), 100)

    def test_order_from_another_warehouse_changes_one_material(self):
        self.add_stock(self.mat_brick, qty=200)
        order = self.make_order(warehouse=self.wh_site, status="transit")
        order.source_warehouse = self.wh_main
        order.save()
        OrderItem.objects.create(order=order, material=self.mat_brick, quantity=10)
        self.receive(order, 100, 10)
        self.correct(
            Transaction.objects.get(
                order=order, material=self.mat_cement, transaction_type="IN"
            ),
            "10",
        )
        self.assertReceived(order, 10, 10)
        self.assertEqual(self.stock(), 190)
        self.assertEqual(self.stock(self.mat_brick), 190)
        self.assertEqual(self.stock(self.mat_brick, self.wh_site), 10)


class OperationDateTests(CorrectionCase):
    def writeoff(self, date):
        return self.client.post(
            reverse("add_transaction"),
            {
                "transaction_type": "OUT",
                "warehouse": self.wh_main.pk,
                "material": self.mat_cement.pk,
                "quantity": "1",
                "date": date,
            },
        )

    def test_impossible_dates_are_refused(self):
        self.add_stock()
        tomorrow = timezone.localdate() + timedelta(days=1)
        for date in ("1900-01-01", "2099-01-01", tomorrow.isoformat(), "not-a-date"):
            with self.subTest(date=date):
                self.writeoff(date)
                self.assertFalse(
                    Transaction.objects.filter(transaction_type="OUT").exists()
                )

    def test_empty_date_means_today(self):
        self.add_stock()
        self.writeoff("")
        txn = Transaction.objects.get(transaction_type="OUT")
        self.assertEqual(txn.date, timezone.localdate())

    def test_transfer_date_is_checked(self):
        self.add_stock()
        self.client.post(
            reverse("add_transfer"),
            {
                "source_warehouse": self.wh_main.pk,
                "target_warehouse": self.wh_site.pk,
                "material": self.mat_cement.pk,
                "quantity": "1",
                "date": "2099-01-01",
            },
        )
        self.assertEqual(self.stock(warehouse=self.wh_site), 0)

    def test_old_operation_keeps_its_date(self):
        txn = self.add_stock(qty=100)
        txn.date = timezone.localdate() - timedelta(days=900)
        txn.save()
        self.correct(txn, "10", price="5")
        self.assertEqual(self.stock(), 10)
        self.correct(txn, "10", price="5", date="1900-01-01")
        txn.refresh_from_db()
        self.assertNotEqual(txn.date.year, 1900)


class ExcessReceiptTests(CorrectionCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order(status="transit")
        self.login_foreman()

    def post(self, quantity, **extra):
        item = self.order.items.get()
        return self.client.post(
            reverse("confirm_receipt", args=[self.order.pk]),
            {f"item_qty_{item.pk}": quantity, **extra},
        )

    def test_more_than_ordered_needs_confirmation(self):
        self.assertContains(self.post("100"), "Більше, ніж замовлено")
        self.assertReceived(self.order, 0)
        self.post("100", confirm_excess="1")
        self.assertReceived(self.order, 100)

    def test_ordered_quantity_needs_none(self):
        self.post("10")
        self.assertStatus(self.order, "completed")


class EditReceivedOrderTests(CorrectionCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order(status="transit")
        self.receive(self.order, 6)
        self.item = self.order.items.get()

    def edit(self, **changes):
        data = {
            "warehouse": self.wh_main.pk,
            "priority": "medium",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "1",
            "items-0-id": self.item.pk,
            "items-0-order": self.order.pk,
            "items-0-material": self.mat_cement.pk,
            "items-0-quantity": "10",
            **changes,
        }
        response = self.client.post(reverse("edit_order", args=[self.order.pk]), data)
        self.order.refresh_from_db()
        self.item = OrderItem.objects.get(pk=self.item.pk)
        return response

    def test_plan_cannot_go_below_received(self):
        self.assertContains(self.edit(**{"items-0-quantity": "5"}), "Уже прийнято 6")
        self.assertEqual(self.item.quantity, 10)

    def test_received_item_cannot_be_removed_or_replaced(self):
        self.assertContains(self.edit(**{"items-0-DELETE": "on"}), "вже прийнято")
        self.edit(**{"items-0-material": self.mat_brick.pk})
        self.assertEqual(self.item.material, self.mat_cement)

    def test_object_stays(self):
        self.edit(warehouse=self.wh_site.pk)
        self.assertEqual(self.order.warehouse, self.wh_main)

    def test_form_shows_the_expected_date(self):
        # Порожнє поле після збереження стерло б дату
        self.order.expected_date = timezone.localdate()
        self.order.save()
        page = self.client.get(reverse("edit_order", args=[self.order.pk]))
        self.assertContains(page, f'value="{timezone.localdate().isoformat()}"')

    def test_order_closes_when_nothing_is_left_to_wait_for(self):
        self.edit(**{"items-0-quantity": "6"})
        self.assertEqual(self.order.status, "completed")


class ButtonTests(CorrectionCase):
    def page(self, order):
        return self.client.get(reverse("manager_order_detail", args=[order.pk]))

    def test_manager_buttons_follow_the_status(self):
        for status, edit, delete, reject in (
            ("new", True, True, True),
            ("approved", True, False, True),
            ("transit", True, False, True),
            ("completed", False, False, False),
            ("rejected", False, True, False),
        ):
            with self.subTest(status=status):
                order = self.make_order(status=status)
                html = self.page(order).content.decode()
                for name, shown in (
                    ("edit_order", edit),
                    ("delete_order", delete),
                    ("order_reject", reject),
                ):
                    self.assertEqual(reverse(name, args=[order.pk]) in html, shown)

    def test_receipt_has_a_link_to_correct_it(self):
        order = self.make_order(status="transit")
        self.receive(order, 4)
        link = reverse(
            "edit_transaction", args=[Transaction.objects.get(order=order).pk]
        )
        self.assertContains(self.page(order), link)
        self.assertNotContains(self.page(order), "order_reject")
        self.login_foreman()
        page = self.client.get(reverse("foreman_order_detail", args=[order.pk]))
        self.assertNotContains(page, link)

    def test_foreman_cancels_only_own_new_order(self):
        own = self.make_order()
        colleague = self.make_order(user=self.other_user)
        self.login_foreman()
        for order, shown in ((own, True), (colleague, False)):
            link = reverse("delete_order", args=[order.pk])
            page = self.client.get(reverse("foreman_order_detail", args=[order.pk]))
            self.assertEqual(link in page.content.decode(), shown)
            self.client.post(link)
            self.assertEqual(Order.objects.filter(pk=order.pk).exists(), not shown)
