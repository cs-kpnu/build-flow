"""
ТТН у прийомі: номер і фото зберігаються в кожній поставці й видні на сторінках заявки.
"""

import shutil
import tempfile
from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from warehouse.models import OrderItem, Transaction
from warehouse.services import inventory
from warehouse.tests.base import BaseTestCase

_MEDIA = tempfile.mkdtemp()


def photo(name="ttn.png"):
    buf = BytesIO()
    Image.new("RGB", (4, 4), "white").save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@override_settings(MEDIA_ROOT=_MEDIA)
class ReceiptWaybillTests(BaseTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.order = self.make_order(status="transit")  # 10 кг цементу
        self.item = self.order.items.get()
        self.url = reverse("confirm_receipt", args=[self.order.pk])
        self.login_foreman()

    def receive(self, qty="10", before="0", **extra):
        return self.client.post(
            self.url,
            {f"item_qty_{self.item.pk}": qty, "received_before": before, **extra},
        )

    def test_number_and_photo_are_saved_with_the_delivery(self):
        self.receive(waybill_number=" 59000123456789 ", proof_photo=photo())
        txn = Transaction.objects.get(order=self.order)
        self.assertEqual(txn.waybill_number, "59000123456789")
        self.assertTrue(txn.photo)

    def test_number_is_optional(self):
        self.receive()
        self.assertEqual(Transaction.objects.get(order=self.order).waybill_number, "")

    def test_each_part_keeps_its_own_document(self):
        self.receive("4", waybill_number="А-1")
        self.receive("6", before="4.000", waybill_number="А-2")
        deliveries = inventory.order_deliveries(self.order)
        self.assertEqual([d["waybill_number"] for d in deliveries], ["А-1", "А-2"])
        self.assertEqual(
            [d["rows"][0].quantity for d in deliveries], [Decimal("4"), Decimal("6")]
        )

    def test_materials_of_one_delivery_are_shown_together(self):
        second = OrderItem.objects.create(
            order=self.order, material=self.mat_brick, quantity=Decimal("3")
        )
        self.receive(
            waybill_number="А-1",
            proof_photo=photo(),
            **{f"item_qty_{second.pk}": "3"},
        )
        (delivery,) = inventory.order_deliveries(self.order)
        self.assertEqual(len(delivery["rows"]), 2)
        self.assertEqual(delivery["received_by"], self.foreman_user)

    def test_trashed_receipt_is_not_shown(self):
        self.receive(waybill_number="А-1")
        inventory.soft_delete_transaction(Transaction.objects.get(order=self.order))
        self.assertEqual(inventory.order_deliveries(self.order), [])

    def test_too_long_number_is_an_error_and_keeps_what_was_typed(self):
        resp = self.receive("7", waybill_number="9" * 51)
        self.assertContains(resp, "Номер ТТН задовгий")
        self.assertContains(resp, "9" * 51)
        self.assertContains(resp, 'value="7"')
        self.assertFalse(Transaction.objects.filter(order=self.order).exists())

    def test_number_survives_an_error_in_the_form(self):
        resp = self.receive("abc", waybill_number="А-1")
        self.assertContains(resp, 'value="А-1"')

    def test_refused_delivery_leaves_the_number_in_the_order_history(self):
        self.receive(refuse_delivery="1", waybill_number="А-1", comment="Мокре")
        self.assertIn("ТТН № А-1. Причина: Мокре", self.order.comments.last().text)

    def test_refusal_without_a_number_reads_as_before(self):
        self.receive(refuse_delivery="1", comment="Мокре")
        self.assertEqual(
            self.order.comments.last().text, "🚫 Поставку повернуто. Причина: Мокре"
        )

    def test_number_is_visible_everywhere_the_delivery_is(self):
        self.receive(waybill_number="<b>А-1</b>", proof_photo=photo())
        txn = Transaction.objects.get(order=self.order)
        shown = "&lt;b&gt;А-1&lt;/b&gt;"
        foreman_page = self.client.get(
            reverse("foreman_order_detail", args=[self.order.pk])
        )
        self.assertContains(foreman_page, shown)
        self.assertContains(foreman_page, txn.photo.url)
        self.assertContains(self.client.get(reverse("delivery_history")), shown)
        self.login_staff()
        for name, args in (
            ("manager_order_detail", [self.order.pk]),
            ("transaction_detail", [txn.pk]),
            ("movement_history", []),
        ):
            with self.subTest(name):
                self.assertContains(self.client.get(reverse(name, args=args)), shown)

    def test_transfer_keeps_the_number_on_the_receiving_side(self):
        self.add_stock(warehouse=self.wh_other, qty=50)
        self.order.source_warehouse = self.wh_other
        self.order.save()
        self.receive(waybill_number="А-1")
        numbers = dict(
            Transaction.objects.filter(order=self.order).values_list(
                "transaction_type", "waybill_number"
            )
        )
        self.assertEqual(numbers, {"IN": "А-1", "OUT": ""})

    def test_history_names_the_person_who_received(self):
        """Раніше тут стояв автор заявки, навіть коли товар прийняв хтось інший."""
        self.order.created_by = self.staff_user
        self.order.save()
        self.foreman_user.first_name = "Микола"
        self.foreman_user.save()
        self.receive()
        self.assertContains(self.client.get(reverse("delivery_history")), "Микола")
