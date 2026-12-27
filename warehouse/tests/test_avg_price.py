"""
Середня ціна: переміщення її не змінюють, а прихід без ціни не вважається безкоштовним.
"""

from decimal import Decimal

from warehouse.services import inventory
from warehouse.tests.base import BaseTestCase


class AvgPriceIgnoresTransfersTests(BaseTestCase):
    def test_transfer_does_not_skew_average(self):
        inventory.create_incoming(
            self.mat_cement, self.wh_main, 100, self.staff_user, price=Decimal("10.00")
        )
        inventory.create_transfer(
            user=self.staff_user,
            material=self.mat_cement,
            source_warehouse=self.wh_main,
            target_warehouse=self.wh_site,
            quantity=100,
        )
        inventory.create_incoming(
            self.mat_cement, self.wh_main, 100, self.staff_user, price=Decimal("20.00")
        )
        self.mat_cement.refresh_from_db()
        # (100*10 + 100*20) / 200 = 15; з переміщенням було б (1000+1000+2000)/300 = 13.33
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("15.00"))

    def test_transfer_order_receipt_does_not_skew_average(self):
        from warehouse.models import Order, OrderItem

        inventory.create_incoming(
            self.mat_cement, self.wh_main, 100, self.staff_user, price=Decimal("10.00")
        )
        order = Order.objects.create(
            warehouse=self.wh_site,
            source_warehouse=self.wh_main,
            status="transit",
            created_by=self.staff_user,
        )
        item = OrderItem.objects.create(
            order=order, material=self.mat_cement, quantity=Decimal("50")
        )
        inventory.process_order_receipt(order, {item.id: "50"}, self.staff_user)
        inventory.create_incoming(
            self.mat_cement, self.wh_main, 100, self.staff_user, price=Decimal("20.00")
        )
        self.mat_cement.refresh_from_db()
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("15.00"))


class AvgPriceIgnoresZeroPriceTests(BaseTestCase):
    def test_zero_price_incoming_does_not_lower_average(self):
        inventory.create_incoming(
            self.mat_cement, self.wh_main, 100, self.staff_user, price=Decimal("10.00")
        )
        # Початкові залишки без ціни
        inventory.create_incoming(
            self.mat_cement, self.wh_site, 300, self.staff_user, price=Decimal("0")
        )
        inventory.create_incoming(
            self.mat_cement, self.wh_main, 100, self.staff_user, price=Decimal("20.00")
        )
        self.mat_cement.refresh_from_db()
        # 400 шт. по відомій ціні 10 і 100 по 20: (4000 + 2000) / 500 = 12.
        # Якби нуль був ціною, вийшло б 3000 / 500 = 6
        self.assertEqual(self.mat_cement.current_avg_price, Decimal("12.00"))
