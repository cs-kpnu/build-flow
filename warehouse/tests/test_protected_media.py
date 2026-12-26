"""
Завантажені файли віддаються лише після входу і лише користувачам
із доступом до складу, якого стосується файл.
"""

import os
import shutil
import tempfile

from django.test import override_settings

from warehouse.models import Transaction
from warehouse.tests.base import BaseTestCase

_MEDIA = tempfile.mkdtemp()


def _write(rel_path, content=b"img"):
    full = os.path.join(_MEDIA, rel_path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(content)


@override_settings(MEDIA_ROOT=_MEDIA, MEDIA_X_ACCEL_REDIRECT=False)
class ProtectedMediaTests(BaseTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.own_order = self.make_order(warehouse=self.wh_main)
        self.own_order.proof_photo = "orders/proofs/own.png"
        self.own_order.save()
        self.foreign_order = self.make_order(
            warehouse=self.wh_other, user=self.staff_user
        )
        self.foreign_order.request_photo = "orders/requests/foreign.png"
        self.foreign_order.save()
        txn = self.add_stock(warehouse=self.wh_main, qty=1)
        Transaction.objects.filter(pk=txn.pk).update(photo="transactions/t.png")
        for p in (
            "orders/proofs/own.png",
            "orders/requests/foreign.png",
            "transactions/t.png",
            "avatars/a.png",
            "orders/proofs/orphan.png",
        ):
            _write(p)

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get("/media/orders/proofs/own.png")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/accounts/login/", resp["Location"])

    def test_foreman_gets_file_of_own_warehouse(self):
        self.login_foreman()
        resp = self.client.get("/media/orders/proofs/own.png")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(b"".join(resp.streaming_content), b"img")

    def test_foreman_gets_own_transaction_photo(self):
        self.login_foreman()
        self.assertEqual(self.client.get("/media/transactions/t.png").status_code, 200)

    def test_foreman_cannot_get_file_of_foreign_warehouse(self):
        self.login_foreman()
        self.assertEqual(
            self.client.get("/media/orders/requests/foreign.png").status_code, 404
        )

    def test_staff_gets_any_file(self):
        self.login_staff()
        self.assertEqual(
            self.client.get("/media/orders/requests/foreign.png").status_code, 200
        )

    def test_file_not_linked_to_any_record_is_hidden(self):
        self.login_staff()
        self.assertEqual(
            self.client.get("/media/orders/proofs/orphan.png").status_code, 404
        )

    def test_avatars_for_any_logged_in_user(self):
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get("/media/avatars/a.png").status_code, 200)

    def test_path_traversal_is_rejected(self):
        self.login_staff()
        self.assertEqual(self.client.get("/media/../manage.py").status_code, 404)
        self.assertEqual(
            self.client.get("/media/avatars/../../manage.py").status_code, 404
        )

    @override_settings(MEDIA_X_ACCEL_REDIRECT=True)
    def test_x_accel_redirect_mode(self):
        self.login_foreman()
        resp = self.client.get("/media/orders/proofs/own.png")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp["X-Accel-Redirect"], "/protected-media/orders/proofs/own.png"
        )
        self.assertEqual(resp["Content-Type"], "image/png")
