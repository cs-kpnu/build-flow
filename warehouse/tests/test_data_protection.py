"""
Захист даних: кошик, очищення, резервні копії, обмеження спроб входу.
"""

import io
import os
import shutil
import tarfile
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock, skipUnless

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from warehouse.forms import validate_image_file
from warehouse.models import Order, OrderItem, Transaction
from warehouse.services import inventory, stocktake

from .base import BaseTestCase


class TrashTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.login_staff()

    def stock(self, warehouse):
        return stocktake.stock_by_material(warehouse).get(self.mat_cement.pk, 0)

    def transfer(self, qty=10):
        group = inventory.create_transfer(
            self.staff_user, self.mat_cement, self.wh_main, self.wh_site, qty
        )
        return Transaction.objects.filter(transfer_group_id=group).order_by("pk")

    def average(self):
        self.mat_cement.refresh_from_db()
        return self.mat_cement.current_avg_price


class TrashTests(TrashTestCase):
    def test_purging_one_half_removes_the_whole_transfer(self):
        self.add_stock(qty=50)
        out_half, _ = self.transfer()
        inventory.soft_delete_transaction(out_half)
        self.client.post(reverse("delete_transaction_permanent", args=[out_half.pk]))
        self.assertFalse(
            Transaction.all_objects.filter(transfer_group_id__isnull=False).exists()
        )
        self.assertEqual(self.stock(self.wh_main), Decimal("50"))

    def test_orphan_half_cannot_be_restored(self):
        """Половину могли видалити назавжди ще до цього виправлення."""
        self.add_stock(qty=50)
        out_half, in_half = self.transfer()
        inventory.soft_delete_transaction(out_half)
        Transaction.all_objects.get(pk=out_half.pk).hard_delete()
        resp = self.client.post(
            reverse("restore_transaction", args=[in_half.pk]), follow=True
        )
        self.assertContains(resp, "видалено назавжди")
        self.assertEqual(self.stock(self.wh_site), 0)

    def test_average_price_follows_deleted_and_restored_receipt(self):
        self.add_stock(qty=10, price=Decimal("10"))
        wrong = self.add_stock(qty=10, price=Decimal("1000"))
        self.assertEqual(self.average(), Decimal("505.00"))
        self.client.post(reverse("delete_transaction", args=[wrong.pk]))
        self.assertEqual(self.average(), Decimal("10.00"))
        self.client.post(reverse("restore_transaction", args=[wrong.pk]))
        self.assertEqual(self.average(), Decimal("505.00"))

    def test_admin_deletion_goes_through_the_trash(self):
        self.login_super()
        receipt = self.add_stock(qty=50)
        out_half, in_half = self.transfer()
        url = reverse("admin:warehouse_transaction_changelist")
        for selected in (receipt, in_half):
            self.client.post(
                url,
                {
                    "action": "delete_selected",
                    "_selected_action": [selected.pk],
                    "post": "yes",
                },
            )
        # Прихід уже частково витрачено, тож він лишається, а переміщення в кошику
        self.assertTrue(Transaction.objects.filter(pk=receipt.pk).exists())
        self.assertEqual(
            Transaction.all_objects.filter(
                pk__in=[out_half.pk, in_half.pk], is_deleted=True
            ).count(),
            2,
        )

    def test_admin_bulk_order_deletion_keeps_the_order_in_trash(self):
        order = self.make_order()
        self.login_super()
        self.client.post(
            reverse("admin:warehouse_order_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [order.pk],
                "post": "yes",
            },
        )
        self.assertTrue(Order.all_objects.get(pk=order.pk).is_deleted)


class TransferOrderTests(TrashTestCase):
    def test_same_material_twice_cannot_overdraw_the_source(self):
        self.add_stock(qty=10)
        order = Order.objects.create(
            warehouse=self.wh_site, source_warehouse=self.wh_main, status="transit"
        )
        items = [
            OrderItem.objects.create(order=order, material=self.mat_cement, quantity=7)
            for _ in range(2)
        ]
        with self.assertRaises(inventory.InsufficientStockError):
            inventory.process_order_receipt(
                order, {i.pk: 7 for i in items}, self.staff_user
            )
        self.assertEqual(self.stock(self.wh_main), Decimal("10"))


class CleanupTests(TrashTestCase):
    def run_command(self, *args):
        out = io.StringIO()
        call_command("cleanup_transactions", *args, stdout=out)
        return out.getvalue()

    def age(self, *txns, days=400):
        Transaction.all_objects.filter(pk__in=[t.pk for t in txns]).update(
            date=timezone.localdate() - timedelta(days=days),
            deleted_at=timezone.now() - timedelta(days=days),
        )

    def test_live_history_is_never_deleted(self):
        receipt = self.add_stock(qty=100)
        self.age(receipt)
        inventory.create_writeoff(self.mat_cement, self.wh_main, 10, self.staff_user)
        self.run_command("--days=365", "--confirm")
        self.assertEqual(self.stock(self.wh_main), Decimal("90"))

    def test_only_old_trash_is_purged_and_only_when_confirmed(self):
        old, fresh = self.add_stock(qty=1), self.add_stock(qty=2)
        for txn in (old, fresh):
            inventory.soft_delete_transaction(txn)
        self.age(old)
        self.assertIn("1 транзакцій", self.run_command())
        self.assertEqual(Transaction.all_objects.count(), 2)
        self.run_command("--confirm")
        self.assertEqual(Transaction.all_objects.get(), fresh)

    def test_half_of_a_transfer_is_not_purged(self):
        self.add_stock(qty=50)
        out_half, _ = self.transfer()
        # Так лишала базу стара версія команди
        Transaction.objects.filter(pk=out_half.pk).update(is_deleted=True)
        self.age(out_half)
        self.run_command("--confirm")
        self.assertTrue(Transaction.all_objects.filter(pk=out_half.pk).exists())

    def test_old_dangerous_flags_are_refused(self):
        with self.assertRaises(CommandError):
            call_command("cleanup_transactions", "--hard-delete", "--confirm")


class BackupTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.backups = self.folder / "copies"
        media = self.folder / "media"
        media.mkdir()
        (media / "photo.jpg").write_bytes(b"photo")
        folders = override_settings(BACKUP_DIR=self.backups, MEDIA_ROOT=media)
        folders.enable()
        self.addCleanup(folders.disable)

    def run_backup(self, *args):
        call_command("backup", *args, stdout=io.StringIO())

    def names(self, pattern="*"):
        return sorted(p.name for p in self.backups.glob(pattern))

    @skipUnless(shutil.which("pg_dump"), "потрібен pg_dump")
    def test_dump_is_a_readable_private_archive(self):
        self.run_backup("--with-media")
        (dump,) = self.backups.glob("db_*.dump")
        self.assertEqual(dump.read_bytes()[:5], b"PGDMP")
        if os.name == "posix":
            self.assertEqual(dump.stat().st_mode & 0o777, 0o600)
        (photos,) = self.backups.glob("media_*.tar.gz")
        with tarfile.open(photos) as archive:
            self.assertIn("media/photo.jpg", archive.getnames())

    def test_failed_dump_leaves_nothing_and_keeps_old_copies(self):
        self.backups.mkdir()
        (self.backups / "db_2020-01-01_000000.dump").touch()
        failed = mock.Mock(returncode=1, stderr="no connection")
        with (
            mock.patch("shutil.which", return_value="pg_dump"),
            mock.patch("subprocess.run", return_value=failed),
            self.assertRaisesMessage(CommandError, "no connection"),
        ):
            self.run_backup("--keep=1")
        self.assertEqual(self.names(), ["db_2020-01-01_000000.dump"])

    def test_missing_pg_dump_is_explained(self):
        with (
            mock.patch("shutil.which", return_value=None),
            self.assertRaisesMessage(CommandError, "postgresql-client"),
        ):
            self.run_backup()

    def test_password_is_not_in_the_command_line(self):
        done = mock.Mock(returncode=0)
        with (
            mock.patch("shutil.which", return_value="pg_dump"),
            mock.patch("subprocess.run", return_value=done) as run,
            mock.patch.dict(settings.DATABASES["default"], {"PASSWORD": "s3cret"}),
        ):
            self.run_backup()
        self.assertNotIn("s3cret", " ".join(map(str, run.call_args.args[0])))
        self.assertEqual(run.call_args.kwargs["env"]["PGPASSWORD"], "s3cret")

    def test_only_old_copies_are_dropped(self):
        self.backups.mkdir()
        for day in range(1, 5):
            (self.backups / f"db_2020-01-0{day}_000000.dump").touch()
        (self.backups / "notes.txt").touch()
        done = mock.Mock(returncode=0)
        with (
            mock.patch("shutil.which", return_value="pg_dump"),
            mock.patch("subprocess.run", return_value=done),
        ):
            self.run_backup("--keep=2")
        names = self.names()
        self.assertEqual(len(names), 3)
        self.assertIn("db_2020-01-04_000000.dump", names)
        self.assertIn("notes.txt", names)


class LoginLimitTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def attempt(self, url="/accounts/login/", password="wrong", **headers):
        data = {"username": "admin", "password": password}
        return self.client.post(url, data, **headers).status_code

    def test_admin_login_shares_the_limit(self):
        for _ in range(5):
            self.assertEqual(self.attempt(), 200)
            self.assertEqual(self.attempt("/admin/login/"), 200)
        self.assertEqual(self.attempt("/admin/login/"), 429)
        self.assertEqual(self.attempt(password="pass"), 429)

    def test_forged_header_does_not_reset_the_limit(self):
        codes = [
            self.attempt(HTTP_X_FORWARDED_FOR=f"10.0.0.{n}, 10.1.1.{n}")
            for n in range(11)
        ]
        self.assertEqual(codes[-1], 429)

    @override_settings(BEHIND_PROXY=True)
    def test_behind_proxy_clients_are_told_apart(self):
        for n in range(10):
            self.attempt(HTTP_X_FORWARDED_FOR=f"1.1.1.{n}, 7.7.7.7")
        self.assertEqual(self.attempt(HTTP_X_FORWARDED_FOR="7.7.7.7"), 429)
        self.assertEqual(self.attempt(HTTP_X_FORWARDED_FOR="8.8.8.8"), 200)

    def test_successful_logins_are_not_counted(self):
        for _ in range(12):
            self.assertEqual(self.attempt(password="pass"), 302)

    def test_admin_login_still_works(self):
        self.assertEqual(self.attempt("/admin/login/", "pass"), 302)
        self.assertEqual(self.client.get("/admin/").status_code, 200)


class ImageFormatTests(BaseTestCase):
    def test_other_format_renamed_to_jpg_is_refused(self):
        for image_format, allowed in (("TIFF", False), ("JPEG", True)):
            buffer = io.BytesIO()
            Image.new("RGB", (2, 2)).save(buffer, image_format)
            uploaded = SimpleUploadedFile("photo.jpg", buffer.getvalue())
            with self.subTest(image_format):
                if allowed:
                    validate_image_file(uploaded)
                else:
                    with self.assertRaises(ValidationError):
                        validate_image_file(uploaded)
