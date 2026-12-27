"""
Кеш-утиліти для часто запитуваних lookups.

Доступ до складів тут не кешується: локальний кеш у кожного процесу gunicorn свій, і
людина ще кілька хвилин бачила б об'єкт, доступ до якого вже забрали.

Стратегія:
- Кешуємо прості списки, а не QuerySet-и (QuerySet-и lazy і не серіалізуються).
- TTL = 5 хвилин (300 сек) — відповідає CACHES['default']['TIMEOUT'].
- Інвалідація через сигнали (signals.py).

Ключі:
  mat_select          — список (id, name, unit, article) для autocomplete
"""

import logging
from django.core.cache import cache

logger = logging.getLogger("warehouse")

TIMEOUT = 300  # 5 хвилин

# --------------------------------------------------------------------------- #
# МАТЕРІАЛИ (для autocomplete / Select-ів)                                    #
# --------------------------------------------------------------------------- #

_KEY_MAT_SELECT = "mat_select"


def get_materials_for_select():
    """
    Повертає list[dict] {id, name, unit, article} відсортований за name.
    Використовується в AJAX autocomplete і формах.
    Кешується на TIMEOUT.
    """
    from warehouse.models import Material

    cached = cache.get(_KEY_MAT_SELECT)
    if cached is not None:
        return cached

    data = list(
        Material.objects.order_by("name").values("id", "name", "unit", "article")
    )
    cache.set(_KEY_MAT_SELECT, data, TIMEOUT)
    return data


def invalidate_material_cache():
    """Скидає кеш списку матеріалів."""
    cache.delete(_KEY_MAT_SELECT)
