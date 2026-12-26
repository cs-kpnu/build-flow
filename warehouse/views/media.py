"""
Віддача завантажених файлів (фото заявок, ТТН, транзакцій, аватари) лише
авторизованим користувачам із доступом до складу, якого стосується файл.

У розробці файл віддає сам Django. У продакшені з nginx увімкніть
DJANGO_MEDIA_X_ACCEL_REDIRECT=True: тоді Django лише перевіряє доступ, а файл
віддає nginx через внутрішню location /protected-media/ (див. README).
"""

import mimetypes
import os
import posixpath

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse

from ..models import Order, Transaction
from .utils import check_access


def _safe_path(path):
    """Нормалізує шлях і відкидає спроби вийти за межі MEDIA_ROOT."""
    norm = posixpath.normpath(path).lstrip("/")
    if norm.startswith("..") or norm in ("", ".") or "\\" in norm or "\x00" in norm:
        raise Http404
    return norm


def _warehouses_for_file(path):
    """Склади, до яких прив'язаний файл. None — файл ні до чого не прив'язаний."""
    if path.startswith("avatars/"):
        return []  # аватари бачить будь-який авторизований користувач
    whs = []
    if path.startswith("orders/"):
        for order in Order.all_objects.filter(
            request_photo=path
        ) | Order.all_objects.filter(proof_photo=path):
            whs.append(order.warehouse_id)
    if path.startswith(("orders/proofs/", "transactions/")):
        whs.extend(
            Transaction.all_objects.filter(photo=path).values_list(
                "warehouse_id", flat=True
            )
        )
    return whs or None


@login_required
def protected_media(request, path):
    path = _safe_path(path)
    warehouses = _warehouses_for_file(path)
    if warehouses is None:
        raise Http404("Файл не знайдено.")
    if warehouses and not any(
        check_access(request.user, wh_id) for wh_id in warehouses
    ):
        # 404, а не 403, щоб не підтверджувати існування чужого файлу
        raise Http404("Файл не знайдено.")

    full_path = os.path.join(settings.MEDIA_ROOT, path)

    if getattr(settings, "MEDIA_X_ACCEL_REDIRECT", False):
        response = HttpResponse()
        response["X-Accel-Redirect"] = "/protected-media/" + path
        content_type, _ = mimetypes.guess_type(path)
        response["Content-Type"] = content_type or "application/octet-stream"
        return response

    try:
        return FileResponse(open(full_path, "rb"))
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise Http404("Файл не знайдено.") from exc
