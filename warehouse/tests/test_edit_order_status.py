"""
Прораб редагує лише нові заявки, менеджер — будь-які незакриті.
"""

from django.urls import reverse

from warehouse.tests.base import BaseTestCase


class ForemanEditOnlyNewOrdersTests(BaseTestCase):
    def test_foreman_can_edit_new_order(self):
        order = self.make_order(status="new")
        self.login_foreman()
        resp = self.client.get(reverse("edit_order", args=[order.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_foreman_cannot_edit_after_new(self):
        for status in ("rfq", "approved", "purchasing", "transit"):
            with self.subTest(status=status):
                order = self.make_order(status=status)
                self.login_foreman()
                resp = self.client.get(reverse("edit_order", args=[order.pk]))
                self.assertRedirects(
                    resp,
                    reverse("foreman_order_detail", args=[order.pk]),
                    fetch_redirect_response=False,
                )

    def test_foreman_post_to_approved_order_changes_nothing(self):
        order = self.make_order(status="approved")
        item = order.items.first()
        self.login_foreman()
        self.client.post(
            reverse("edit_order", args=[order.pk]),
            {
                "warehouse": order.warehouse.pk,
                "items-TOTAL_FORMS": "1",
                "items-INITIAL_FORMS": "1",
                "items-MIN_NUM_FORMS": "0",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-id": item.pk,
                "items-0-order": order.pk,
                "items-0-material": item.material.pk,
                "items-0-quantity": "999.000",
                "items-0-DELETE": "",
            },
        )
        item.refresh_from_db()
        self.assertNotEqual(str(item.quantity), "999.000")

    def test_staff_can_still_edit_approved_order(self):
        order = self.make_order(status="approved")
        self.login_staff()
        resp = self.client.get(reverse("edit_order", args=[order.pk]))
        self.assertEqual(resp.status_code, 200)
