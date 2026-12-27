"""Сторінки не залежать від чужих серверів: усе оформлення й скрипти свої."""

import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from warehouse.models import Material, Order, OrderItem, Warehouse

TEMPLATES = Path(settings.BASE_DIR) / "warehouse" / "templates"
# Ресурс, який браузер завантажує сам: скрипт, стиль, картинка, шрифт
EXTERNAL = re.compile(
    r"""<(?:script|link|img|iframe|source)\b[^>]*?\b(?:src|href)\s*=\s*["'](?:https?:)?//"""
    r"""|url\(\s*["']?(?:https?:)?//|@import""",
    re.I | re.S,
)
STATIC_TAG = re.compile(r"""\{%\s*static\s+["']([^"']+)["']\s*%\}""")


class LocalAssetsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("boss", password="x", is_staff=True)
        cls.wh = Warehouse.objects.create(name="Склад")
        cls.order = Order.objects.create(warehouse=cls.wh, created_by=cls.user)
        material = Material.objects.create(name="Цемент", unit="кг", article="C-1")
        OrderItem.objects.create(order=cls.order, material=material, quantity=1)

    def setUp(self):
        self.client.force_login(self.user)

    def test_templates_load_nothing_from_other_hosts(self):
        bad = [
            f"{path.relative_to(TEMPLATES)}: {match.group(0)[:80]}"
            for path in TEMPLATES.rglob("*.html")
            for match in EXTERNAL.finditer(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(bad, [])

    def test_every_static_file_in_templates_exists(self):
        names = {
            name
            for path in TEMPLATES.rglob("*.html")
            for name in STATIC_TAG.findall(path.read_text(encoding="utf-8"))
        }
        self.assertIn("vendor/bootstrap/bootstrap.min.css", names)
        self.assertEqual([n for n in sorted(names) if not finders.find(n)], [])

    def test_vendor_files_do_not_ask_for_missing_source_maps(self):
        # collectstatic з маніфестом зупиняється, якщо карти немає поруч
        for path in (Path(settings.BASE_DIR) / "static" / "vendor").rglob("*.min.*"):
            self.assertNotIn(b"sourceMappingURL", path.read_bytes(), path.name)

    def test_policy_allows_only_own_files(self):
        policy = self.client.get(reverse("index"), follow=True)[
            "Content-Security-Policy"
        ]
        self.assertNotIn("http", policy)
        self.assertIn("script-src 'self'", policy)

    def test_printed_order_draws_qr_itself(self):
        response = self.client.get(reverse("print_order_pdf", args=[self.order.pk]))
        url = "http://testserver" + reverse("confirm_receipt", args=[self.order.pk])
        self.assertContains(response, f'data-url="{url}"')
        self.assertContains(response, "vendor/qrcodejs/qrcode.min.js")
        self.assertNotContains(response, "qrserver")

    def test_qr_labels_use_local_library(self):
        response = self.client.get(
            reverse("print_order_qr_labels", args=[self.order.pk])
        )
        self.assertContains(response, "vendor/qrcodejs/qrcode.min.js")
        self.assertNotContains(response, "integrity=")
