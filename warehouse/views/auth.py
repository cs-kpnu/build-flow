"""
Вхід з обмеженням спроб: 10 невдалих за 5 хвилин з однієї IP.

Рахуємо лише невдалі спроби, щоб офіс за однією адресою не заблокував себе
звичайними входами. Той самий лічильник діє для входу в адмінку.
"""

import logging
from functools import wraps

from django.contrib import admin
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.http import HttpResponse

from ..client_ip import get_client_ip

logger = logging.getLogger("warehouse")

_LOGIN_RATE_LIMIT = 10  # невдалих спроб
_LOGIN_RATE_WINDOW = 300  # 5 хвилин


def limit_login_attempts(view):
    """Обгортка для сторінки входу: після ліміту невдалих спроб відповідає 429."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.method != "POST":
            return view(request, *args, **kwargs)

        ip = get_client_ip(request) or "unknown"
        key = f"login_failures:{ip}"
        if cache.get(key, 0) >= _LOGIN_RATE_LIMIT:
            logger.warning("Login rate limit exceeded for IP %s", ip)
            return HttpResponse(
                "Забагато спроб входу. Спробуйте через 5 хвилин.",
                status=429,
                content_type="text/plain; charset=utf-8",
            )

        response = view(request, *args, **kwargs)
        # Успішний вхід перенаправляє, невдалий показує форму ще раз
        if response.status_code == 200:
            # add не продовжує вікно, якщо лічильник уже є
            if not cache.add(key, 1, timeout=_LOGIN_RATE_WINDOW):
                try:
                    cache.incr(key)
                except ValueError:  # вікно закінчилося між add та incr
                    cache.set(key, 1, timeout=_LOGIN_RATE_WINDOW)
        return response

    return wrapper


login_view = limit_login_attempts(
    LoginView.as_view(template_name="registration/login.html")
)
admin_login_view = limit_login_attempts(admin.site.login)
