"""Інвентаризація та перенесення початкових залишків з Excel."""

import io
import json
from decimal import Decimal
from unittest import mock

import openpyxl
from django.urls import reverse

from warehouse.models import AuditLog, Material, Transaction
from warehouse.services import inventory, stocktake

from .base import BaseTestCase


def make_file(*rows, name="stock.xlsx"):
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    buffer.seek(0)
    buffer.name = name
    return buffer


HEADERS = ("Назва", "Артикул", "Од.", "Кількість", "Ціна")


class StocktakeTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("stock_count")
        self.login_staff()

    def post(self, action, **data):
        return self.client.post(
            self.url, {"action": action, "warehouse": self.wh_main.pk, **data}
        )

    def upload(self, *rows):
        return self.post("upload", excel_file=make_file(*rows))

    def apply(self, review, **extra):
        return self.post("apply", payload=review.context["payload"], **extra)

    def stock(self, material, warehouse=None):
        warehouse = warehouse or self.wh_main
        return stocktake.stock_by_material(warehouse).get(material.pk, Decimal(0))


class ImportStockTests(StocktakeTestCase):
    def test_own_table_with_title_rows_becomes_stock(self):
        review = self.upload(
            ("ТОВ Будівельник, залишки на 27.12",),
            (),
            ("№", "Найменування матеріалу", "Код", "Од. вим.", "Залишок", "Ціна, грн"),
            (1, "Cement", "CEM-001", "kg", "1 234,5", "61,40"),
            (2, "Пісок річковий", None, "т", 12, 800),
        )
        self.assertEqual(review.status_code, 200)
        self.assertEqual(review.context["errors"], [])
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertFalse(Material.objects.filter(name="Пісок річковий").exists())

        done = self.apply(review, comment="Іван")
        self.assertEqual(done.context["step"], "done")
        self.assertEqual(self.stock(self.mat_cement), Decimal("1234.5"))
        sand = Material.objects.get(name="Пісок річковий")
        self.assertEqual((sand.unit, sand.article), ("т", None))
        self.assertEqual(sand.current_avg_price, Decimal("800"))
        self.assertEqual(self.stock(sand), Decimal("12"))
        self.mat_cement.refresh_from_db()
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("61.40"))
        self.assertIn("Іван", AuditLog.objects.latest("pk").new_value)

    def test_same_file_twice_does_not_double_stock(self):
        rows = (HEADERS, ("Cement", "CEM-001", "kg", 100, 50), ("Нове", "", "шт", 5, 1))
        self.apply(self.upload(*rows))
        again = self.upload(*rows)
        self.assertEqual(again.context["summary"]["changes"], 0)
        self.assertEqual(self.stock(self.mat_cement), Decimal("100"))
        self.assertEqual(Material.objects.filter(name="Нове").count(), 1)

    def test_bad_rows_are_reported_and_left_out(self):
        review = self.upload(
            HEADERS,
            ("Cement", "", "т", 5, 50),
            ("Brick", "", "pcs", "багато", 50),
            ("Brick", "", "pcs", -3, 50),
            ("Цвяхи", "", "кг", None, 50),
            (None, None, None, 7, None),
            ("Дріт", "", "кг", 2, None),
        )
        self.assertEqual(len(review.context["errors"]), 3)
        self.assertEqual([r["new"]["name"] for r in review.context["review"]], ["Дріт"])
        self.assertEqual(review.context["summary"]["unpriced"], 1)

    def test_repeated_material_is_summed_with_average_price(self):
        review = self.upload(
            HEADERS, ("Cement", "", "kg", 10, 40), ("cement ", "", "KG", 30, 60)
        )
        row = review.context["review"][0]
        self.assertEqual((row["fact"], row["price"]), (Decimal("40"), Decimal("55.00")))
        self.assertEqual(len(review.context["notes"]), 1)

    def test_same_name_in_catalog_needs_article(self):
        Material.objects.create(name="Cement", unit="kg", article="CEM-002")
        review = self.upload(
            HEADERS, ("Cement", "", "kg", 1, 1), ("Cement", "CEM-002", "kg", 1, 1)
        )
        self.assertEqual(len(review.context["errors"]), 1)
        self.assertEqual(review.context["review"][0]["material"].article, "CEM-002")

    def test_unreadable_files_are_refused(self):
        book = make_file(("Дата", "Сума"), (1, 2))
        broken = io.BytesIO(b"not excel")
        broken.name = "x.xlsx"
        for uploaded in (book, broken, make_file(HEADERS, name="old.xls")):
            with self.subTest(uploaded.name):
                resp = self.post("upload", excel_file=uploaded)
                self.assertEqual(resp.status_code, 200)
                self.assertNotIn("step", resp.context)
                self.assertTrue(list(resp.context["messages"]))
        with mock.patch.object(stocktake, "MAX_FILE_SIZE", 10):
            self.assertNotIn("step", self.upload(HEADERS).context)
        with mock.patch.object(stocktake, "MAX_ROWS", 1):
            rows = [("Cement", "", "kg", 1, 1)] * 2
            self.assertNotIn("step", self.upload(HEADERS, *rows).context)

    def test_sheet_can_be_filled_and_uploaded_back(self):
        self.add_stock(qty=10)
        self.add_stock(material=self.mat_brick, qty=100)
        Material.objects.filter(pk=self.mat_brick.pk).update(name="=Brick")
        resp = self.client.get(
            reverse("stock_count_sheet"), {"warehouse": self.wh_main.pk}
        )
        book = openpyxl.load_workbook(io.BytesIO(resp.content))
        sheet = book.active
        self.assertEqual(sheet.max_row, 3)
        for row in range(2, 4):
            sheet.cell(row=row, column=6, value=sheet.cell(row=row, column=5).value - 1)
        buffer = io.BytesIO()
        book.save(buffer)
        buffer.seek(0)
        buffer.name = "sheet.xlsx"
        review = self.post("upload", excel_file=buffer)
        self.assertEqual(review.context["errors"], [])
        self.assertEqual(review.context["summary"]["shortage"], 2)
        self.assertEqual(review.context["summary"]["new"], 0)

    def test_sheet_of_empty_warehouse_lists_whole_catalog(self):
        resp = self.client.get(
            reverse("stock_count_sheet"), {"warehouse": self.wh_site.pk}
        )
        sheet = openpyxl.load_workbook(io.BytesIO(resp.content)).active
        self.assertEqual(sheet.max_row, 1 + Material.objects.count())


class CountTests(StocktakeTestCase):
    def setUp(self):
        super().setUp()
        self.add_stock(qty=10)
        self.add_stock(material=self.mat_brick, qty=100)
        self.before = Transaction.objects.count()

    def count(self, **facts):
        return self.post(
            "manual", **{f"fact_{getattr(self, k).pk}": v for k, v in facts.items()}
        )

    def test_shortage_is_a_loss_and_surplus_is_a_receipt(self):
        review = self.count(mat_cement="8,5", mat_brick="104")
        self.assertEqual(Transaction.objects.count(), self.before)
        self.apply(review)
        self.assertEqual(self.stock(self.mat_cement), Decimal("8.5"))
        self.assertEqual(self.stock(self.mat_brick), Decimal("104"))
        loss = Transaction.objects.get(transaction_type="LOSS")
        self.assertEqual((loss.quantity, loss.price), (Decimal("1.5"), Decimal("50")))
        self.assertIn("за обліком 10, фактично 8,5", loss.description)
        self.mat_brick.refresh_from_db()
        self.assertEqual(self.mat_brick.current_avg_price, Decimal("10"))

    def test_zero_is_counted_and_empty_is_not(self):
        review = self.count(mat_cement="0", mat_brick="")
        self.assertEqual(len(review.context["review"]), 1)
        self.apply(review)
        self.assertEqual(self.stock(self.mat_cement), Decimal("0"))
        self.assertEqual(self.stock(self.mat_brick), Decimal("100"))

    def test_mistyped_number_keeps_the_rest_of_the_form(self):
        resp = self.count(mat_cement="8", mat_brick="1O4")
        self.assertNotIn("step", resp.context)
        self.assertContains(resp, 'value="1O4"')
        self.assertContains(resp, 'value="8"')

    def test_double_click_applies_once(self):
        review = self.count(mat_cement="8")
        self.apply(review)
        second = self.apply(review)
        self.assertEqual(second.context["step"], "review")
        self.assertEqual(second.context["summary"]["changes"], 0)
        self.assertEqual(Transaction.objects.count(), self.before + 1)

    def test_stock_changed_during_review_stops_everything(self):
        review = self.count(mat_cement="8", mat_brick="90")
        inventory.create_writeoff(self.mat_cement, self.wh_main, 1, self.staff_user)
        resp = self.apply(review)
        self.assertEqual(resp.context["step"], "review")
        self.assertEqual(self.stock(self.mat_brick), Decimal("100"))
        diffs = {r["material"].name: r["diff"] for r in resp.context["review"]}
        self.assertEqual(diffs, {"Cement": Decimal("-1"), "Brick": Decimal("-10")})
        self.apply(resp)
        self.assertEqual(self.stock(self.mat_cement), Decimal("8"))

    def test_material_added_during_review_is_not_duplicated(self):
        review = self.upload(HEADERS, ("Пісок", "", "т", 5, 1))
        sand = Material.objects.create(name="Пісок", unit="т")
        resp = self.apply(review)
        self.assertEqual(resp.context["review"][0]["material"], sand)
        self.apply(resp)
        self.assertEqual(self.stock(sand), Decimal("5"))
        self.assertEqual(Material.objects.filter(name="Пісок").count(), 1)

    def test_other_warehouses_are_untouched(self):
        self.add_stock(warehouse=self.wh_site, qty=7)
        self.apply(self.count(mat_cement="1"))
        self.assertEqual(self.stock(self.mat_cement, self.wh_site), Decimal("7"))

    def test_forged_payload_changes_nothing(self):
        good = {
            "id": self.mat_cement.pk,
            "new": None,
            "fact": "5",
            "price": None,
            "expected": "10",
        }
        for bad in (
            "",
            "{}",
            "[]",
            "[1]",
            json.dumps([{**good, "fact": "-5"}]),
            json.dumps([{**good, "fact": None}]),
            json.dumps([{**good, "expected": "NaN"}]),
            json.dumps([{**good, "id": 999999}]),
            json.dumps([{**good, "id": None}]),
            json.dumps([good, good]),
        ):
            with self.subTest(bad):
                resp = self.post("apply", payload=bad)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(Transaction.objects.count(), self.before)

    def test_only_managers_can_count(self):
        self.login_foreman()
        for name in ("stock_count", "stock_count_sheet"):
            resp = self.client.get(reverse(name), {"warehouse": self.wh_main.pk})
            self.assertEqual(resp.status_code, 403)

    def test_unknown_warehouse_is_404(self):
        for value in ("999999", "abc"):
            resp = self.client.get(self.url, {"warehouse": value})
            self.assertEqual(resp.status_code, 404)


class CatalogImportTests(BaseTestCase):
    def test_missing_columns_do_not_erase_existing_values(self):
        Material.objects.filter(pk=self.mat_cement.pk).update(
            min_limit=5, characteristics="М400"
        )
        self.login_staff()
        self.client.post(
            reverse("import_materials"),
            {"excel_file": make_file(("Назва", "Артикул"), ("Cement", "CEM-001"))},
        )
        self.mat_cement.refresh_from_db()
        self.assertEqual(self.mat_cement.unit, "kg")
        self.assertEqual(self.mat_cement.min_limit, Decimal("5"))
        self.assertEqual(self.mat_cement.characteristics, "М400")
