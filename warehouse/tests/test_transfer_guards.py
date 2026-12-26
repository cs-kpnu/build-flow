"""
Захисні перевірки переміщень у сервісному шарі та дата за замовчуванням у формі.
"""

from decimal import Decimal

from django.utils import timezone

from warehouse.models import Transaction
from warehouse.services import inventory
from warehouse.tests.base import BaseTestCase
from warehouse.views.transactions import TransferForm


class TransferGuardTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.add_stock(qty=50)

    def test_negative_quantity_is_rejected(self):
        with self.assertRaises(inventory.InvalidQuantityError):
            inventory.create_transfer(
                user=self.staff_user,
                material=self.mat_cement,
                source_warehouse=self.wh_main,
                target_warehouse=self.wh_site,
                quantity=Decimal("-5"),
            )
        self.assertFalse(Transaction.objects.filter(warehouse=self.wh_site).exists())

    def test_zero_quantity_is_rejected(self):
        with self.assertRaises(inventory.InvalidQuantityError):
            inventory.create_transfer(
                user=self.staff_user,
                material=self.mat_cement,
                source_warehouse=self.wh_main,
                target_warehouse=self.wh_site,
                quantity=0,
            )

    def test_same_warehouse_is_rejected(self):
        with self.assertRaises(ValueError):
            inventory.create_transfer(
                user=self.staff_user,
                material=self.mat_cement,
                source_warehouse=self.wh_main,
                target_warehouse=self.wh_main,
                quantity=5,
            )

    def test_valid_transfer_still_works(self):
        group_id = inventory.create_transfer(
            user=self.staff_user,
            material=self.mat_cement,
            source_warehouse=self.wh_main,
            target_warehouse=self.wh_site,
            quantity=5,
        )
        self.assertEqual(
            Transaction.objects.filter(transfer_group_id=group_id).count(), 2
        )


class TransferFormDateTests(BaseTestCase):
    def test_initial_date_is_computed_per_form(self):
        # initial має бути функцією, а не датою, зафіксованою під час запуску сервера
        initial = TransferForm.base_fields["date"].initial
        self.assertTrue(callable(initial))
        self.assertEqual(initial(), timezone.localdate())
