"""
Люди: облікові записи, ролі, доступ до об'єктів і тимчасові паролі.

Хто кого може змінювати, вирішує roles.can_manage_person. Записи не видаляються, лише
вимикаються: за ними лишаються заявки й операції.
"""

from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.crypto import get_random_string
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from ..decorators import staff_required
from ..forms_manage import PersonForm
from ..roles import FOREMAN, ROLE_LABELS, can_manage_person, user_role
from .manage import form_changes
from .utils import log_audit

# Без схожих літер і цифр: пароль часто диктують телефоном
_PASSWORD_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"


def _managed_person_or_403(request, pk):
    person = get_object_or_404(User.objects.select_for_update(), pk=pk)
    if not can_manage_person(request.user, person):
        raise PermissionDenied("Цей обліковий запис змінює головний адміністратор.")
    return person


@sensitive_variables("password")
def _password_page(request, person, is_new):
    """Дає тимчасовий пароль і показує його один раз. У журнал він не потрапляє."""
    password = get_random_string(10, _PASSWORD_CHARS)
    person.set_password(password)
    person.save(update_fields=["password"])
    return render(
        request,
        "warehouse/manage/person_password.html",
        {"person": person, "password": password, "is_new": is_new},
    )


@staff_required
def people(request):
    users = (
        User.objects.select_related("profile")
        .prefetch_related("profile__warehouses", "groups")
        .order_by("-is_active", "first_name", "username")
    )
    rows = [
        {
            "person": user,
            "role": ROLE_LABELS[user_role(user)],
            "is_foreman": user_role(user) == FOREMAN,
            "can_manage": can_manage_person(request.user, user),
        }
        for user in users
    ]
    return render(request, "warehouse/manage/people.html", {"rows": rows})


@staff_required
@never_cache
@transaction.atomic
def person_edit(request, pk=None):
    person = _managed_person_or_403(request, pk) if pk else None
    form = PersonForm(request.POST or None, instance=person, actor=request.user)
    if request.method == "POST" and form.is_valid():
        changes = form_changes(form)
        saved = form.save()
        name = saved.get_full_name() or saved.username
        if changes:
            log_audit(
                request,
                "UPDATE" if person else "CREATE",
                saved,
                new_val=f"Людина: {name} ({saved.username})",
                changed_fields=changes,
            )
        if (
            form.cleaned_data["role"] == FOREMAN
            and not form.cleaned_data["warehouses"].exists()
        ):
            messages.warning(
                request,
                f"{name} поки не має жодного об'єкта, тож не побачить складу й заявок.",
            )
        if not person:
            return _password_page(request, saved, is_new=True)
        messages.success(request, f"Збережено: {name}.")
        return redirect("people")

    return render(
        request,
        "warehouse/manage/person_form.html",
        {"form": form, "person": person},
    )


@staff_required
@require_POST
@never_cache
@transaction.atomic
def person_password(request, pk):
    """Новий тимчасовий пароль. Усі відкриті сеанси людини завершуються."""
    person = _managed_person_or_403(request, pk)
    log_audit(request, "UPDATE", person, new_val=f"Новий пароль для {person.username}")
    return _password_page(request, person, is_new=False)


@staff_required
@require_POST
@transaction.atomic
def person_access(request, pk):
    """Вимикає або знову вмикає вхід."""
    person = _managed_person_or_403(request, pk)
    person.is_active = request.POST.get("active") == "1"
    person.save(update_fields=["is_active"])
    state = "увімкнено" if person.is_active else "вимкнено"
    log_audit(request, "UPDATE", person, new_val=f"Вхід {state}: {person.username}")
    messages.success(
        request, f"Вхід {state}: {person.get_full_name() or person.username}."
    )
    return redirect("people")
