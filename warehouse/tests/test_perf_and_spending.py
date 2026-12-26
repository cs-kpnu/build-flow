"""
Звіти без запиту на кожен рядок і коректні витрати (без переміщень).
"""

from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from warehouse.models import ConstructionStage, Material, StageLimit
from warehouse.services import inventory
from warehouse.tests.base import BaseTestCase
from warehouse.views.utils import get_stage_fact_map


class StageFactMapTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.rebar = Material.objects.create(
            name="Арматура А500", unit="t", article="RB-1"
        )
        self.stage = ConstructionStage.objects.create(
            name="Фундамент", warehouse=self.wh_main
        )
        self.limit = StageLimit.objects.create(
            stage=self.stage, material=self.rebar, planned_quantity=Decimal("10")
        )
        self.add_stock(material=self.rebar, warehouse=self.wh_main, qty=20, price=100)
        inventory.create_writeoff(
            self.rebar, self.wh_main, 3, self.staff_user, stage=self.stage
        )
        inventory.create_writeoff(
            self.rebar, self.wh_main, 2, self.staff_user, stage=self.stage
        )

    def test_fact_is_summed_per_stage_and_material(self):
        facts = get_stage_fact_map([self.limit])
        self.assertEqual(facts[(self.stage.id, self.rebar.id)], Decimal("5.000"))

    def test_writeoffs_from_other_warehouse_are_ignored(self):
        self.add_stock(material=self.rebar, warehouse=self.wh_site, qty=10, price=100)
        inventory.create_writeoff(
            self.rebar, self.wh_site, 4, self.staff_user, stage=self.stage
        )
        facts = get_stage_fact_map([self.limit])
        self.assertEqual(facts[(self.stage.id, self.rebar.id)], Decimal("5.000"))

    def test_rebar_report_query_count_does_not_grow_with_rows(self):
        self.login_staff()
        self.client.get(reverse("rebar_analytics"))  # прогрів кешу/сесії
        with CaptureQueriesContext(connection) as one_row:
            self.client.get(reverse("rebar_analytics"))

        for i in range(5):
            stage = ConstructionStage.objects.create(
                name=f"Етап {i}", warehouse=self.wh_main
            )
            StageLimit.objects.create(
                stage=stage, material=self.rebar, planned_quantity=Decimal("1")
            )
        with CaptureQueriesContext(connection) as many_rows:
            resp = self.client.get(reverse("rebar_analytics"))

        self.assertEqual(len(resp.context["report_data"]), 6)
        self.assertEqual(len(many_rows.captured_queries), len(one_row.captured_queries))


class SpendingExcludesTransfersTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.add_stock(qty=100, price=Decimal("10.00"))
        # Справжня витрата: 5 * 10 = 50
        inventory.create_writeoff(self.mat_cement, self.wh_main, 5, self.staff_user)
        # Переміщення: не витрата
        inventory.create_transfer(
            user=self.staff_user,
            material=self.mat_cement,
            source_warehouse=self.wh_main,
            target_warehouse=self.wh_site,
            quantity=20,
        )

    def test_project_dashboard_total_spent(self):
        self.login_staff()
        resp = self.client.get(reverse("project_dashboard"))
        self.assertEqual(Decimal(resp.context["total_spent"]), Decimal("50.00"))

    def test_objects_comparison_spent(self):
        self.login_staff()
        resp = self.client.get(reverse("objects_comparison"))
        spent = {row["name"]: row["spent"] for row in resp.context["data"]}
        self.assertEqual(spent[self.wh_main.name], Decimal("50.00"))
        self.assertEqual(spent[self.wh_site.name], Decimal("0.00"))
