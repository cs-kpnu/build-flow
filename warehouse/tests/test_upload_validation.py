"""
Перевірка файлів, що завантажуються під час прийому товару та імпорту матеріалів.
"""

import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from warehouse.models import Transaction
from warehouse.tests.base import BaseTestCase

_MEDIA = tempfile.mkdtemp()


def _png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "white").save(buf, format="PNG")
    return buf.getvalue()


@override_settings(MEDIA_ROOT=_MEDIA)
class ReceiptPhotoValidationTests(BaseTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.order = self.make_order(status="purchasing")
        self.item = self.order.items.first()
        self.login_foreman()

    def _post(self, upload):
        return self.client.post(
            reverse("confirm_receipt", args=[self.order.pk]),
            {
                f"item_qty_{self.item.pk}": "10",
                "proof_photo": upload,
            },
        )

    def test_html_file_is_rejected(self):
        upload = SimpleUploadedFile(
            "ttn.html", b"<script>alert(1)</script>", content_type="text/html"
        )
        resp = self._post(upload)
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "purchasing")
        self.assertFalse(Transaction.objects.filter(order=self.order).exists())

    def test_renamed_non_image_is_rejected(self):
        upload = SimpleUploadedFile(
            "ttn.png", b"not really a png", content_type="image/png"
        )
        self._post(upload)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "purchasing")

    def test_real_image_is_accepted(self):
        upload = SimpleUploadedFile("ttn.png", _png_bytes(), content_type="image/png")
        resp = self._post(upload)
        self.assertEqual(resp.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "completed")


class ImportOnlyXlsxTests(BaseTestCase):
    def test_xls_is_rejected_with_clear_message(self):
        self.login_staff()
        upload = SimpleUploadedFile(
            "materials.xls", b"old excel", content_type="application/vnd.ms-excel"
        )
        resp = self.client.post(reverse("import_materials"), {"excel_file": upload})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, ".xlsx")
