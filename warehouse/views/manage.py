"""
Об'єкти, етапи з планами й довідники: екрани менеджера замість адмінки.
"""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from ..decorators import staff_required
from ..forms_manage import (
    CategoryForm,
    MaterialForm,
    ObjectForm,
    PlanFormSet,
    PriceFormSet,
    StageForm,
    SupplierForm,
)
from ..models import (
    Category,
    ConstructionStage,
    Material,
    StageLimit,
    Supplier,
    SupplierPrice,
    Warehouse,
)
from .utils import log_audit


def is_used(obj, ignoring=()):
    """
    Чи посилаються на запис інші. Кошик теж рахується: з нього запис можуть повернути.
    ignoring: моделі, які належать самому запису й зникають разом із ним.
    """
    for relation in obj._meta.related_objects:
        model = relation.related_model
        if relation.many_to_many or model in ignoring:
            continue
        if model._base_manager.filter(**{relation.field.name: obj}).exists():
            return True
    return False


def _shown(form, name, value):
    """Значення поля так, як його бачить людина."""
    field = form.fields[name]
    if value in (None, "", []):
        return "—"
    if isinstance(value, bool):
        return "так" if value else "ні"
    if hasattr(field, "queryset"):
        many = isinstance(value, (list, tuple)) or hasattr(value, "all")
        rows = value if many else [value]
        keys = [getattr(row, "pk", row) for row in rows]
        return ", ".join(
            str(o) for o in field.queryset.model.objects.filter(pk__in=keys)
        )
    if getattr(field, "choices", None):
        return str(dict(field.choices).get(value, value))
    return str(value)


def form_changes(form):
    """Змінені поля для журналу дій: {поле: {label, old, new}}."""
    return {
        name: {
            "label": str(form.fields[name].label),
            "old": _shown(form, name, form.initial.get(name)),
            "new": _shown(form, name, form.cleaned_data[name]),
        }
        for name in form.changed_data
    }


def _edit(request, form, title, back, *, what, rows=None, delete_url=None, **extra):
    """
    Показує або зберігає форму запису. rows: набір рядків, що належать запису
    (план етапу, прайс). Повертає (збережений запис або None, сторінка форми або None).
    """
    formset = rows["formset"] if rows else None
    if request.method == "POST":
        valid = form.is_valid()
        if formset is not None:
            valid = formset.is_valid() and valid
        if valid:
            is_new = form.instance.pk is None
            changes = {} if is_new else form_changes(form)
            with transaction.atomic():
                obj = form.save()
                if formset is not None:
                    formset.instance = obj
                    formset.save()
                    if formset.has_changed():
                        changes["rows"] = {
                            "label": rows["title"],
                            "old": "—",
                            "new": f"змінено, рядків тепер {rows['count'](obj)}",
                        }
                if is_new or changes:
                    log_audit(
                        request,
                        "CREATE" if is_new else "UPDATE",
                        obj,
                        new_val=f"{what}: {obj}",
                        changed_fields=changes or None,
                    )
            messages.success(request, f"Збережено: {obj.name}.")
            return obj, None

    page = render(
        request,
        "warehouse/manage/form.html",
        {
            "form": form,
            "rows": rows,
            "page_title": title,
            "back": back,
            "delete_url": delete_url,
            **extra,
        },
    )
    return None, page


def _delete(request, obj, what, back, *, ignoring=(), refusal):
    """Видаляє запис, на який ніщо не посилається. Інакше пояснює, чому ні."""
    with transaction.atomic():
        # Блокуємо рядок: паралельна операція не встигне на нього послатися
        type(obj)._base_manager.select_for_update().get(pk=obj.pk)
        if is_used(obj, ignoring):
            messages.error(request, refusal)
            return redirect(back)
        name = str(obj)
        log_audit(request, "DELETE", obj, old_val=f"{what}: {name}")
        obj.delete()
    messages.success(request, f"Видалено: {name}.")
    return redirect(back)


# ==============================================================================
# ОБ'ЄКТИ
# ==============================================================================


@staff_required
def object_list(request):
    objects = (
        Warehouse.objects.select_related("responsible_user")
        .annotate(
            stage_count=Count("stages", distinct=True),
            open_stage_count=Count(
                "stages", filter=Q(stages__completed=False), distinct=True
            ),
            people_count=Count(
                "userprofile",
                filter=Q(userprofile__user__is_active=True),
                distinct=True,
            ),
        )
        .order_by("name")
    )
    return render(request, "warehouse/manage/objects.html", {"objects": objects})


@staff_required
def object_edit(request, pk=None):
    obj = get_object_or_404(Warehouse, pk=pk) if pk else None
    saved, page = _edit(
        request,
        ObjectForm(request.POST or None, instance=obj),
        obj.name if obj else "Новий об'єкт",
        reverse("object_detail", args=[pk]) if obj else reverse("object_list"),
        what="Об'єкт",
        delete_url=obj
        and not is_used(obj, ignoring=(ConstructionStage,))
        and reverse("object_delete", args=[pk]),
        delete_note="Разом з об'єктом зникнуть його етапи й плани.",
    )
    return page or redirect("object_detail", pk=saved.pk)


@staff_required
def object_detail(request, pk):
    """Етапи об'єкта й люди, які на ньому працюють."""
    obj = get_object_or_404(Warehouse.objects.select_related("responsible_user"), pk=pk)
    stages = obj.stages.annotate(plan_count=Count("limits")).order_by(
        "completed", "start_date", "pk"
    )
    people = (
        obj.userprofile_set.filter(user__is_active=True)
        .select_related("user")
        .order_by("user__first_name", "user__username")
    )
    return render(
        request,
        "warehouse/manage/object_detail.html",
        {"object": obj, "stages": stages, "people": people},
    )


@staff_required
@require_POST
def object_delete(request, pk):
    return _delete(
        request,
        get_object_or_404(Warehouse, pk=pk),
        "Об'єкт",
        "object_list",
        ignoring=(ConstructionStage,),
        refusal="Цей об'єкт не можна видалити: за ним є заявки або операції.",
    )


# ==============================================================================
# ЕТАПИ
# ==============================================================================


@staff_required
def stage_edit(request, pk=None, object_pk=None):
    if pk:
        stage = get_object_or_404(
            ConstructionStage.objects.select_related("warehouse"), pk=pk
        )
    else:
        stage = ConstructionStage(warehouse=get_object_or_404(Warehouse, pk=object_pk))
    back = reverse("object_detail", args=[stage.warehouse_id])
    formset = PlanFormSet(
        request.POST or None,
        instance=stage,
        queryset=StageLimit.objects.select_related("material").order_by(
            "material__name"
        ),
    )
    _, page = _edit(
        request,
        StageForm(request.POST or None, instance=stage),
        f"{stage.name if pk else 'Новий етап'}, {stage.warehouse.name}",
        back,
        what="Етап",
        rows={
            "formset": formset,
            "title": "План матеріалів",
            "note": "Скільки кожного матеріалу має піти на етап. З цим порівнюються списання.",
            "count": lambda saved: saved.limits.count(),
        },
        delete_url=pk
        and not is_used(stage, ignoring=(StageLimit,))
        and reverse("stage_delete", args=[pk]),
        delete_note="Разом з етапом зникне його план.",
    )
    return page or redirect(back)


@staff_required
@require_POST
def stage_delete(request, pk):
    stage = get_object_or_404(
        ConstructionStage.objects.select_related("warehouse"), pk=pk
    )
    return _delete(
        request,
        stage,
        "Етап",
        reverse("object_detail", args=[stage.warehouse_id]),
        ignoring=(StageLimit,),
        refusal="Цей етап не можна видалити: на нього вже списували матеріали. "
        "Позначте його завершеним.",
    )


# ==============================================================================
# ДОВІДНИКИ
# ==============================================================================


@staff_required
def references(request):
    """Категорії й постачальники. Матеріали мають свій каталог."""
    return render(
        request,
        "warehouse/manage/references.html",
        {
            "categories": Category.objects.annotate(
                material_count=Count("material")
            ).order_by("name"),
            "suppliers": Supplier.objects.annotate(
                price_count=Count("prices")
            ).order_by("name"),
            "material_count": Material.objects.count(),
        },
    )


@staff_required
def category_edit(request, pk=None):
    category = get_object_or_404(Category, pk=pk) if pk else None
    _, page = _edit(
        request,
        CategoryForm(request.POST or None, instance=category),
        category.name if category else "Нова категорія",
        reverse("references"),
        what="Категорія",
        delete_url=category
        and not is_used(category)
        and reverse("category_delete", args=[pk]),
    )
    return page or redirect("references")


@staff_required
@require_POST
def category_delete(request, pk):
    return _delete(
        request,
        get_object_or_404(Category, pk=pk),
        "Категорія",
        "references",
        refusal="У цій категорії є матеріали. Спершу перенесіть їх в іншу.",
    )


@staff_required
def supplier_edit(request, pk=None):
    supplier = get_object_or_404(Supplier, pk=pk) if pk else None
    formset = PriceFormSet(
        request.POST or None,
        instance=supplier or Supplier(),
        queryset=SupplierPrice.objects.select_related("material").order_by(
            "material__name"
        ),
    )
    _, page = _edit(
        request,
        SupplierForm(request.POST or None, instance=supplier),
        supplier.name if supplier else "Новий постачальник",
        reverse("references"),
        what="Постачальник",
        rows={
            "formset": formset,
            "title": "Прайс",
            "note": "Ці ціни підставляються в заявку, коли вибираєте постачальника.",
            "count": lambda saved: saved.prices.count(),
        },
        delete_url=supplier
        and not is_used(supplier, ignoring=(SupplierPrice,))
        and reverse("supplier_delete", args=[pk]),
        delete_note="Разом із постачальником зникне його прайс.",
    )
    return page or redirect("references")


@staff_required
@require_POST
def supplier_delete(request, pk):
    return _delete(
        request,
        get_object_or_404(Supplier, pk=pk),
        "Постачальник",
        "references",
        ignoring=(SupplierPrice,),
        refusal="Цього постачальника не можна видалити: він є в заявках.",
    )


@staff_required
def material_edit(request, pk=None):
    material = get_object_or_404(Material, pk=pk) if pk else None
    saved, page = _edit(
        request,
        MaterialForm(request.POST or None, instance=material),
        material.name if material else "Новий матеріал",
        reverse("material_detail", args=[pk]) if material else reverse("material_list"),
        what="Матеріал",
        delete_url=material
        and not is_used(material, ignoring=(SupplierPrice,))
        and reverse("material_delete", args=[pk]),
    )
    return page or redirect("material_detail", pk=saved.pk)


@staff_required
@require_POST
def material_delete(request, pk):
    return _delete(
        request,
        get_object_or_404(Material, pk=pk),
        "Матеріал",
        "material_list",
        ignoring=(SupplierPrice,),
        refusal="Цей матеріал не можна видалити: він є в операціях, заявках або планах.",
    )
