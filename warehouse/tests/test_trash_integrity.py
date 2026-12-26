"""
Кошик транзакцій не ламає залишки: переміщення переноситься цілком,
витрачений прихід не видаляється, списання не відновлюється без товару.
"""

from django.urls import reverse

from warehouse.models import Transaction
from warehouse.services import inventory
from warehouse.tests.base import BaseTestCase


class TransactionTrashIntegrityTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.login_staff()

    def _delete(self, txn):
        return self.client.post(reverse("delete_transaction", args=[txn.pk]))

    def _restore(self, txn):
        return self.client.post(reverse("restore_transaction", args=[txn.pk]))

    def test_deleting_one_half_of_transfer_moves_both(self):
        self.add_stock(qty=50)
        group = inventory.create_transfer(
            user=self.staff_user,
            material=self.mat_cement,
            source_warehouse=self.wh_main,
            target_warehouse=self.wh_site,
            quantity=10,
        )
        out_half = Transaction.objects.get(
            transfer_group_id=group, transaction_type="OUT"
        )
        self._delete(out_half)
        self.assertFalse(Transaction.objects.filter(transfer_group_id=group).exists())
        self.assertEqual(
            Transaction.all_objects.filter(
                transfer_group_id=group, is_deleted=True
            ).count(),
            2,
        )

    def test_restoring_transfer_restores_both(self):
        self.add_stock(qty=50)
        group = inventory.create_transfer(
            user=self.staff_user,
            material=self.mat_cement,
            source_warehouse=self.wh_main,
            target_warehouse=self.wh_site,
            quantity=10,
        )
        half = Transaction.objects.filter(transfer_group_id=group).first()
        self._delete(half)
        self._restore(half)
        self.assertEqual(Transaction.objects.filter(transfer_group_id=group).count(), 2)

    def test_consumed_incoming_cannot_be_deleted(self):
        incoming = self.add_stock(qty=10)
        inventory.create_writeoff(self.mat_cement, self.wh_main, 8, self.staff_user)
        self._delete(incoming)
        self.assertTrue(Transaction.objects.filter(pk=incoming.pk).exists())

    def test_unused_incoming_can_be_deleted(self):
        incoming = self.add_stock(qty=10)
        self._delete(incoming)
        self.assertFalse(Transaction.objects.filter(pk=incoming.pk).exists())

    def test_writeoff_not_restored_without_stock(self):
        self.add_stock(qty=10)
        writeoff = inventory.create_writeoff(
            self.mat_cement, self.wh_main, 6, self.staff_user
        )
        self._delete(writeoff)
        inventory.create_writeoff(self.mat_cement, self.wh_main, 8, self.staff_user)
        self._restore(writeoff)
        self.assertFalse(Transaction.objects.filter(pk=writeoff.pk).exists())
