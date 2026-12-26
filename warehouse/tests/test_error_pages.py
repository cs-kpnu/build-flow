"""
Власні сторінки помилок 403, 404 і 500.
"""

from django.template.loader import render_to_string
from django.test import override_settings
from django.urls import reverse

from warehouse.tests.base import BaseTestCase


@override_settings(DEBUG=False)
class ErrorPagesTests(BaseTestCase):
    def test_404_uses_custom_page(self):
        self.login_foreman()
        resp = self.client.get("/no-such-page/")
        self.assertEqual(resp.status_code, 404)
        self.assertContains(resp, "Сторінку не знайдено", status_code=404)
        self.assertContains(resp, "На головну", status_code=404)

    def test_403_uses_custom_page(self):
        self.login_foreman()
        # Звіти доступні лише менеджеру
        resp = self.client.get(reverse("reports_dashboard"))
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Немає доступу", status_code=403)

    def test_500_renders_without_context(self):
        # Django рендерить 500.html без контексту, тож шаблон не може покладатися на request чи user
        html = render_to_string("500.html")
        self.assertIn("Щось пішло не так", html)
        self.assertNotIn("{%", html)
