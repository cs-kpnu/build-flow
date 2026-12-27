"""Довгі списки діляться на сторінки, а підсумки, Excel і друк беруть усе."""

import io
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import openpyxl
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from warehouse.models import Material, Order, Transaction, UserProfile, Warehouse


class PagingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = User.objects.create_user("boss", password="x", is_staff=True)
        cls.foreman = User.objects.create_user("foreman", password="x")
        cls.wh = Warehouse.objects.create(name="Склад")
        cls.other = Warehouse.objects.create(name="Чужий")
        profile, _ = UserProfile.objects.get_or_create(user=cls.foreman)
        profile.warehouses.add(cls.wh)
        cls.day = date(2026, 3, 1)
        cls.materials = Material.objects.bulk_create(
            Material(
                name=f"Арматура d{i:03}",
                unit="т",
                article=f"A-{i}",
                current_avg_price=Decimal("10"),
            )
            for i in range(120)
        )
        Transaction.objects.bulk_create(
            Transaction(
                warehouse=cls.wh,
                material=material,
                transaction_type=kind,
                quantity=quantity,
                price=Decimal("10"),
                date=cls.day,
                created_by=cls.manager,
            )
            for material in cls.materials
            for kind, quantity in (("IN", 5), ("OUT", 1))
        )

    def setUp(self):
        self.client.force_login(self.manager)

    def pages(self, url, key, param="page", **params):
        """Проходить усі сторінки списку й повертає розміри та рядки."""
        sizes, rows, number = [], [], 1
        while True:
            page = self.client.get(url, {**params, param: number}).context[key]
            sizes.append(len(page))
            rows.extend(page)
            if not page.has_next():
                return sizes, rows
            number += 1

    def test_writeoffs_split_but_totals_and_excel_cover_everything(self):
        url = reverse("writeoff_report")
        sizes, rows = self.pages(url, "page_obj")
        self.assertEqual(sizes, [50, 50, 20])
        self.assertEqual(len({tx.pk for tx in rows}), 120)

        response = self.client.get(url, {"page": 2})
        self.assertEqual(len(response.context["report_data"]), 50)
        self.assertEqual(response.context["stats"]["work_sum"], Decimal("1200"))
        self.assertContains(response, "120 записів")

        excel = self.client.get(url, {"export": "excel", "page": 2})
        sheet = openpyxl.load_workbook(io.BytesIO(excel.content)).active
        names = {cell for row in sheet.iter_rows(values_only=True) for cell in row}
        self.assertTrue({m.name for m in self.materials} <= names)

    def test_stock_balance_split_but_total_covers_everything(self):
        url = reverse("stock_balance_report")
        sizes, rows = self.pages(url, "report_data", warehouse=self.wh.pk)
        self.assertEqual(sizes, [50, 50, 20])
        self.assertEqual(len({row["material"] for row in rows}), 120)
        context = self.client.get(url, {"page": 3}).context
        self.assertEqual(context["total_value"], Decimal("4800.00"))

    def test_orders_split(self):
        Order.objects.bulk_create(
            Order(warehouse=self.wh, created_by=self.manager, status="completed")
            for _ in range(55)
        )
        sizes, rows = self.pages(reverse("order_list"), "orders", status="completed")
        self.assertEqual(sizes, [50, 5])
        self.assertEqual(len({order.pk for order in rows}), 55)

    def test_page_links_keep_filters(self):
        response = self.client.get(
            reverse("writeoff_report"), {"reason": "OUT", "date_from": "2026-01-01"}
        )
        self.assertContains(
            response, 'href="?reason=OUT&amp;date_from=2026-01-01&amp;page=2"'
        )

    def test_wrong_page_number_does_not_break(self):
        for value in ("abc", "0", "-1", "999"):
            for name in ("writeoff_report", "order_list", "stock_balance_report"):
                response = self.client.get(reverse(name), {"page": value})
                self.assertEqual(response.status_code, 200, (name, value))

    def test_print_takes_all_rows(self):
        url = reverse("writeoff_report")
        page = self.client.get(url, {"reason": "OUT", "page": 2})
        self.assertContains(page, 'href="?reason=OUT&amp;print=all"')
        response = self.client.get(url, {"reason": "OUT", "print": "all"})
        self.assertEqual(len(response.context["report_data"]), 120)
        self.assertContains(response, "window.print()")
        self.assertNotContains(response, 'class="pagination')

    def test_print_says_when_rows_are_left_out(self):
        with mock.patch("warehouse.services.paging.PRINT_LIMIT", 100):
            response = self.client.get(reverse("writeoff_report"), {"print": "all"})
        self.assertContains(response, "Тут перші 100 рядків із 120")

    def test_short_list_prints_in_place(self):
        Transaction.objects.exclude(material=self.materials[0]).delete()
        response = self.client.get(reverse("writeoff_report"))
        self.assertNotContains(response, "print=all")
        self.assertNotContains(response, 'class="pagination')

    def test_object_history_shows_every_operation(self):
        """Раніше показувалося лише 100 останніх, а старіших не було де побачити."""
        url = reverse("warehouse_detail", args=[self.wh.pk])
        sizes, rows = self.pages(url, "transactions")
        self.assertEqual(sum(sizes), 240)
        self.assertEqual(len({tx.pk for tx in rows}), 240)
        sizes, _ = self.pages(url, "stock_list", param="stock_page")
        self.assertEqual(sizes, [100, 20])
        self.assertEqual(
            self.client.get(url).context["total_value"], Decimal("4800.00")
        )

    def test_object_history_shows_incoming_transfer(self):
        """Те, що привезли з іншого складу, теж видно в історії об'єкта."""
        group = uuid.uuid4()
        for warehouse, kind in ((self.other, "OUT"), (self.wh, "IN")):
            Transaction.objects.create(
                warehouse=warehouse,
                material=self.materials[0],
                transaction_type=kind,
                quantity=Decimal("77"),
                price=0,
                date=self.day + timedelta(days=5),
                transfer_group_id=group,
                created_by=self.manager,
            )
        response = self.client.get(reverse("warehouse_detail", args=[self.wh.pk]))
        self.assertContains(response, "+77,00")

    def test_trash_lists_are_paged_separately(self):
        for tx in Transaction.objects.filter(transaction_type="OUT")[:60]:
            tx.delete()
        url = reverse("trash")
        sizes, _ = self.pages(url, "deleted_transactions", param="tx_page")
        self.assertEqual(sizes, [50, 10])
        self.assertContains(self.client.get(url), "60</span>")

    def test_foreman_search_covers_the_whole_stock(self):
        self.client.force_login(self.foreman)
        url = reverse("foreman_storage")
        first = self.client.get(url)
        self.assertEqual(len(first.context["stock"]), 50)
        self.assertEqual(first.context["total_items"], 120)
        self.assertNotContains(first, "Арматура d119")

        found = self.client.get(url, {"q": "АРМАТУРА  d119"})
        self.assertEqual([i["name"] for i in found.context["stock"]], ["Арматура d119"])
        self.assertEqual(found.context["total_items"], 120)
        self.assertContains(self.client.get(url, {"q": "цегла"}), "Нічого не знайдено")

    def test_material_names_are_not_cut(self):
        """d12, d16 і d20 відрізняються лише кінцем назви."""
        name = "Арматура рифлена класу А500С для фундаментної плити d12"
        Transaction.objects.exclude(material=self.materials[0]).delete()
        Material.objects.filter(pk=self.materials[0].pk).update(name=name)
        for page in (
            reverse("foreman_storage"),
            reverse("material_list") + "?q=d12",
            reverse("warehouse_detail", args=[self.wh.pk]),
        ):
            user = self.foreman if page == reverse("foreman_storage") else self.manager
            self.client.force_login(user)
            html = self.client.get(page).content.decode()
            self.assertTrue(name in html, page)
            self.assertNotRegex(html, r"text-truncate[^>]*>\s*Арматура")
