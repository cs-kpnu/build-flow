"""
Списання на етап робіт зберігає вибраний етап.
"""

from django.urls import reverse

from warehouse.models import ConstructionStage, Transaction
from warehouse.tests.base import BaseTestCase


class WriteoffStageTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.add_stock(qty=100, price=10)
        self.stage = ConstructionStage.objects.create(
            name="Фундамент", warehouse=self.wh_main
        )
        self.foreign_stage = ConstructionStage.objects.create(
            name="Чужий етап", warehouse=self.wh_other
        )
        self.login_foreman()

    def _post(self, t_type="OUT", stage=None, qty="5"):
        data = {
            "transaction_type": t_type,
            "warehouse": self.wh_main.pk,
            "material": self.mat_cement.pk,
            "quantity": qty,
            "description": "test",
        }
        if stage is not None:
            data["stage"] = stage.pk
        return self.client.post(reverse("add_transaction"), data)

    def test_out_with_stage_saves_stage(self):
        resp = self._post(stage=self.stage)
        self.assertEqual(resp.status_code, 302)
        txn = Transaction.objects.get(transaction_type="OUT")
        self.assertEqual(txn.stage, self.stage)

    def test_stage_of_other_warehouse_is_rejected(self):
        resp = self._post(stage=self.foreign_stage)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Transaction.objects.filter(transaction_type="OUT").exists())

    def test_loss_ignores_stage(self):
        self._post(t_type="LOSS", stage=self.stage)
        txn = Transaction.objects.get(transaction_type="LOSS")
        self.assertIsNone(txn.stage)

    def test_out_without_stage_still_works(self):
        resp = self._post()
        self.assertEqual(resp.status_code, 302)
        self.assertIsNone(Transaction.objects.get(transaction_type="OUT").stage)
