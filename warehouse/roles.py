"""
Ролі користувачів у інтерфейсі.

- Менеджер: is_staff (або суперкористувач). Повний доступ.
- Прораб: звичайний користувач, працює лише зі своїми складами (UserProfile.warehouses).
- Логіст: група Logistics. Бачить монітор логістики, відправляє заявки й друкує їх.
- Фінансист: група Finance. Лише переглядає звіти й аналітику по всіх об'єктах.

Логіст і фінансист без is_staff не мають прав менеджера: не погоджують заявки,
не бачать кошик і не змінюють залишки.
"""

from django.contrib.auth.models import Group

LOGISTICS_GROUP = "Logistics"
FINANCE_GROUP = "Finance"

FOREMAN, LOGISTICS, FINANCE, MANAGER, ADMIN = (
    "foreman",
    "logistics",
    "finance",
    "manager",
    "admin",
)
ROLE_LABELS = {
    FOREMAN: "Прораб",
    LOGISTICS: "Логіст",
    FINANCE: "Фінансист",
    MANAGER: "Менеджер",
    ADMIN: "Головний адміністратор",
}
_ROLE_GROUPS = {
    FOREMAN: "Foreman",
    LOGISTICS: LOGISTICS_GROUP,
    FINANCE: FINANCE_GROUP,
    MANAGER: "Manager",
}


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


# ==============================================================================
# КЕРУВАННЯ ЛЮДЬМИ
# ==============================================================================


def user_role(user):
    """Основна роль людини, та сама, за якою меню показує її розділи."""
    if user.is_superuser:
        return ADMIN
    if user.is_staff:
        return MANAGER
    if is_logistics(user):
        return LOGISTICS
    if is_finance(user):
        return FINANCE
    return FOREMAN


def assignable_roles(actor):
    """
    Менеджер веде прорабів, логістів і фінансистів. Роль менеджера дає повний доступ,
    тому призначає її лише головний адміністратор, а його самого тут не призначає ніхто.
    """
    roles = [FOREMAN, LOGISTICS, FINANCE]
    return roles + [MANAGER] if actor.is_superuser else roles


def can_manage_person(actor, person):
    """
    Змінювати дані, пароль і доступ можна лише тим, чию роль можеш призначити: інакше
    новий пароль відкрив би чужі права. Свої дані людина змінює у профілі.
    """
    return (
        is_manager(actor)
        and actor.pk != person.pk
        and user_role(person) in assignable_roles(actor)
    )


def set_role(person, role):
    """Призначає роль замість попередньої. Інших груп людини не чіпає."""
    if role not in _ROLE_GROUPS:
        raise ValueError(f"Роль {role} тут не призначають.")
    person.is_staff = role == MANAGER
    person.save()
    person.groups.remove(*Group.objects.filter(name__in=_ROLE_GROUPS.values()))
    group, _ = Group.objects.get_or_create(name=_ROLE_GROUPS[role])
    person.groups.add(group)
    person.__dict__.pop("_role_group_names", None)
