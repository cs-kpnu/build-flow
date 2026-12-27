"""
Екрани менеджера замість адмінки: об'єкти, етапи з планами, довідники.
"""

from decimal import Decimal

from django.db.models import ProtectedError
from django.urls import reverse

from warehouse.models import (
    AuditLog,
    Category,
    ConstructionStage,
    Material,
    Order,
    StageLimit,
    Supplier,
    SupplierPrice,
    Transaction,
    Warehouse,
)
from warehouse.services import inventory

from .base import BaseTestCase


def rows(prefix, *items, initial=0):
    data = {f"{prefix}-TOTAL_FORMS": len(items), f"{prefix}-INITIAL_FORMS": initial}
    for i, item in enumerate(items):
        data.update({f"{prefix}-{i}-{name}": value for name, value in item.items()})
    return data


class ManageCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.login_staff()

    def post(self, page, /, *args, **data):
        return self.client.post(reverse(page, args=args), data, follow=True)


class AccessTests(ManageCase):
    def test_only_manager_opens_the_screens(self):
        stage = ConstructionStage.objects.create(warehouse=self.wh_main, name="Стіни")
        pages = [
            ("object_list", []),
            ("object_create", []),
            ("object_detail", [self.wh_main.pk]),
            ("object_edit", [self.wh_main.pk]),
            ("stage_create", [self.wh_main.pk]),
            ("stage_edit", [stage.pk]),
            ("references", []),
            ("category_create", []),
            ("supplier_create", []),
            ("material_create", []),
            ("material_edit", [self.mat_cement.pk]),
            ("people", []),
            ("person_create", []),
        ]
        for name, args in pages:
            with self.subTest(name):
                url = reverse(name, args=args)
                self.login_staff()
                self.assertEqual(self.client.get(url).status_code, 200)
                self.login_foreman()
                self.assertEqual(self.client.get(url).status_code, 403)
                self.client.logout()
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_admin_link_only_for_main_admin(self):
        page = reverse("object_list")
        self.assertNotContains(self.client.get(page), reverse("admin:index"))
        self.login_super()
        self.assertContains(self.client.get(page), reverse("admin:index"))


class ObjectTests(ManageCase):
    def test_create_and_change(self):
        self.post("object_create", name="Новий ЖК", budget_limit="1000")
        obj = Warehouse.objects.get(name="Новий ЖК")
        self.post("object_edit", obj.pk, name="Новий ЖК", budget_limit="2000")
        obj.refresh_from_db()
        self.assertEqual(obj.budget_limit, 2000)
        log = AuditLog.objects.filter(action_type="UPDATE").first()
        self.assertEqual(log.changed_fields["budget_limit"]["new"], "2000")

    def test_same_name_and_negative_budget_are_refused(self):
        count = Warehouse.objects.count()
        self.post("object_create", name=self.wh_main.name.upper(), budget_limit="0")
        self.post("object_create", name="Інший", budget_limit="-1")
        self.assertEqual(Warehouse.objects.count(), count)

    def test_object_with_orders_is_not_deleted(self):
        order = self.make_order(warehouse=self.wh_other)
        order.delete()  # навіть якщо заявка вже в кошику
        self.post("object_delete", self.wh_other.pk)
        self.assertTrue(Warehouse.objects.filter(pk=self.wh_other.pk).exists())
        self.assertTrue(Order.all_objects.filter(pk=order.pk).exists())
        with self.assertRaises(ProtectedError):
            self.wh_other.delete()

    def test_unused_object_is_deleted_with_its_stages(self):
        ConstructionStage.objects.create(warehouse=self.wh_other, name="Стіни")
        self.post("object_delete", self.wh_other.pk)
        self.assertFalse(Warehouse.objects.filter(pk=self.wh_other.pk).exists())
        self.assertFalse(ConstructionStage.objects.exists())

    def test_delete_needs_post(self):
        url = reverse("object_delete", args=[self.wh_other.pk])
        self.assertEqual(self.client.get(url).status_code, 405)


class StageTests(ManageCase):
    def test_stage_with_plan(self):
        self.post(
            "stage_create",
            self.wh_main.pk,
            name="Фундамент",
            start_date="2026-01-10",
            end_date="2026-02-10",
            **rows(
                "limits",
                {"material": self.mat_cement.pk, "planned_quantity": "10.5"},
                {"material": self.mat_brick.pk, "planned_quantity": "3"},
                {"material": "", "planned_quantity": ""},
            ),
        )
        stage = ConstructionStage.objects.get()
        self.assertEqual(stage.warehouse, self.wh_main)
        self.assertEqual(stage.limits.count(), 2)

        page = self.client.get(reverse("stage_edit", args=[stage.pk]))
        self.assertContains(page, 'value="2026-01-10"')

        first, second = stage.limits.order_by("material__name")
        self.post(
            "stage_edit",
            stage.pk,
            name="Фундамент",
            completed="on",
            **rows(
                "limits",
                {
                    "id": first.pk,
                    "material": first.material_id,
                    "planned_quantity": "7",
                },
                {
                    "id": second.pk,
                    "material": second.material_id,
                    "planned_quantity": "3",
                    "DELETE": "on",
                },
                initial=2,
            ),
        )
        stage.refresh_from_db()
        self.assertTrue(stage.completed)
        self.assertEqual(stage.limits.get().planned_quantity, 7)

    def test_mistakes_are_refused(self):
        row = {"material": self.mat_cement.pk, "planned_quantity": "1"}
        cases = {
            "той самий матеріал двічі": rows("limits", row, row),
            "нульовий план": rows("limits", {**row, "planned_quantity": "0"}),
            "кінець до початку": {
                **rows("limits"),
                "start_date": "2026-02-01",
                "end_date": "2026-01-01",
            },
        }
        for case, data in cases.items():
            with self.subTest(case):
                response = self.post(
                    "stage_create", self.wh_main.pk, name="Стіни", **data
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(ConstructionStage.objects.exists())
                self.assertFalse(StageLimit.objects.exists())

    def test_stage_with_writeoffs_is_kept(self):
        stage = ConstructionStage.objects.create(warehouse=self.wh_main, name="Стіни")
        self.add_stock()
        inventory.create_writeoff(
            self.mat_cement, self.wh_main, 1, self.staff_user, stage=stage
        )
        response = self.post("stage_delete", stage.pk)
        self.assertContains(response, "вже списували")
        self.assertEqual(Transaction.objects.filter(stage=stage).count(), 1)

        unused = ConstructionStage.objects.create(warehouse=self.wh_main, name="Дах")
        self.post("stage_delete", unused.pk)
        self.assertFalse(ConstructionStage.objects.filter(pk=unused.pk).exists())


class ReferenceTests(ManageCase):
    def test_material_with_same_name_is_refused(self):
        self.post("material_create", name=" cement ", unit="кг", min_limit="0")
        self.assertEqual(Material.objects.filter(name__iexact="cement").count(), 1)
        self.post("material_create", name="Cement 500", unit="кг", min_limit="5")
        self.assertEqual(Material.objects.get(name="Cement 500").min_limit, 5)

    def test_old_duplicate_can_still_be_changed(self):
        twin = Material.objects.create(name="Cement", unit="кг")
        self.post("material_edit", twin.pk, name="Cement", unit="т", min_limit="0")
        twin.refresh_from_db()
        self.assertEqual(twin.unit, "т")

    def test_used_material_is_kept(self):
        self.add_stock()
        self.post("material_delete", self.mat_cement.pk)
        self.post("material_delete", self.mat_brick.pk)
        self.assertEqual(list(Material.objects.all()), [self.mat_cement])

    def test_supplier_with_prices(self):
        self.post(
            "supplier_create",
            name="БудПостач",
            rating="100",
            **rows("prices", {"material": self.mat_cement.pk, "price": "12.50"}),
        )
        price = SupplierPrice.objects.get()
        self.assertEqual(
            (price.supplier.name, price.price), ("БудПостач", Decimal("12.50"))
        )

    def test_supplier_from_orders_is_kept(self):
        supplier = Supplier.objects.create(name="Постачальник")
        order = self.make_order()
        order.items.update(supplier=supplier)
        self.post("supplier_delete", supplier.pk)
        self.assertTrue(Supplier.objects.exists())
        order.items.update(supplier=None)
        self.post("supplier_delete", supplier.pk)
        self.assertFalse(Supplier.objects.exists())

    def test_category_with_materials_is_kept(self):
        category = Category.objects.create(name="Метал")
        Material.objects.update(category=category)
        self.post("category_delete", category.pk)
        self.assertTrue(Category.objects.exists())
        Material.objects.update(category=None)
        self.post("category_delete", category.pk)
        self.assertFalse(Category.objects.exists())


class AdminSafetyTests(ManageCase):
    def setUp(self):
        super().setUp()
        self.login_super()

    def test_operation_is_read_only_in_admin(self):
        txn = self.add_stock(qty=100)
        url = reverse("admin:warehouse_transaction_change", args=[txn.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {"quantity": "1"}).status_code, 403)
        add = reverse("admin:warehouse_transaction_add")
        self.assertEqual(self.client.get(add).status_code, 403)
        txn.refresh_from_db()
        self.assertEqual(txn.quantity, 100)

    def test_delete_in_admin_is_logged(self):
        txn = self.add_stock()
        self.client.post(
            reverse("admin:warehouse_transaction_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [txn.pk],
                "post": "yes",
            },
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertTrue(
            AuditLog.objects.filter(action_type="DELETE", object_id=txn.pk).exists()
        )

    def test_same_material_name_is_refused_in_admin(self):
        self.client.post(
            reverse("admin:warehouse_material_add"),
            {"name": "Cement", "unit": "кг", "min_limit": "0"},
        )
        self.assertEqual(Material.objects.filter(name="Cement").count(), 1)
