"""
URL configuration for construction_crm project.
"""

from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.http import JsonResponse
from django.db import connection
from warehouse.views.auth import admin_login_view, login_view
from warehouse.views.media import protected_media


def health_check(request):
    """Health check endpoint for load balancers and monitoring."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return JsonResponse({"status": "ok"}, status=200)
    except Exception:
        return JsonResponse({"status": "error"}, status=503)


urlpatterns = [
    # Health check (перед auth для доступу без логіну)
    path("health/", health_check, name="health_check"),
    # Завантажені файли: лише після входу і з доступом до складу (warehouse/views/media.py)
    path(
        settings.MEDIA_URL.strip("/") + "/<path:path>",
        protected_media,
        name="protected_media",
    ),
    # Адмінка Django. Вхід у неї має те саме обмеження спроб, що й звичайний
    path("admin/login/", admin_login_view),
    path("admin/", admin.site.urls),
    # Маршрути вашого додатку (warehouse)
    path("", include("warehouse.urls")),
    # Login з rate limiting (переопрацьовує вбудований accounts/login/)
    path("accounts/login/", login_view, name="login"),
    # Стандартні маршрути аутентифікації (logout, password_change тощо)
    # Django шукатиме шаблони в registration/login.html, але ми їх перевизначили в warehouse/templates/registration
    path("accounts/", include("django.contrib.auth.urls")),
]

# --- MEDIA & STATIC SERVING (DEV MODE) ---
# Цей блок дозволяє відкривати завантажені фотографії (media) в браузері,
# коли проект запущено локально (DEBUG=True).
# У продакшені (Nginx/Apache) це налаштовується на рівні веб-сервера.

if settings.DEBUG:
    # media більше не віддається напряму, лише через protected_media вище
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
