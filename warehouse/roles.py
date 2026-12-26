"""
Ролі користувачів у інтерфейсі.

- Менеджер: is_staff (або суперкористувач). Повний доступ.
- Прораб: звичайний користувач, працює лише зі своїми складами (UserProfile.warehouses).
- Логіст: група Logistics. Бачить монітор логістики, відправляє заявки й друкує їх.
- Фінансист: група Finance. Лише переглядає звіти й аналітику по всіх об'єктах.

Логіст і фінансист без is_staff не мають прав менеджера: не погоджують заявки,
не бачать кошик і не змінюють залишки.
"""

LOGISTICS_GROUP = "Logistics"
FINANCE_GROUP = "Finance"


def _group_names(user):
    """Назви груп користувача, кешовані на об'єкті user на час запиту."""
    if not user.is_authenticated:
        return frozenset()
    cached = getattr(user, "_role_group_names", None)
    if cached is None:
        cached = frozenset(user.groups.values_list("name", flat=True))
        user._role_group_names = cached
    return cached


def is_manager(user):
    return user.is_authenticated and (user.is_staff or user.is_superuser)


def is_logistics(user):
    return LOGISTICS_GROUP in _group_names(user)


def is_finance(user):
    return FINANCE_GROUP in _group_names(user)


def can_view_reports(user):
    """Звіти й аналітика по всіх об'єктах: менеджер або фінансист."""
    return is_manager(user) or is_finance(user)


def can_ship(user):
    """Монітор логістики й відправка заявок: менеджер або логіст."""
    return is_manager(user) or is_logistics(user)
