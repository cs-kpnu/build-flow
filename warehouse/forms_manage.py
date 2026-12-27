"""
Форми для довідників, об'єктів і людей: те, що раніше вели лише в адмінці.
"""

from decimal import Decimal

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.forms import inlineformset_factory

from .models import (
    Category,
    ConstructionStage,
    Material,
    StageLimit,
    Supplier,
    SupplierPrice,
    UserProfile,
    Warehouse,
)
from .roles import ROLE_LABELS, assignable_roles, set_role, user_role


class PersonChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        return user.get_full_name() or user.username


class QuantityInput(forms.NumberInput):
    """Без зайвих нулів: «100.000» легко прочитати як сто тисяч."""

    def __init__(self, attrs=None):
        super().__init__({"step": "0.001", "inputmode": "decimal", **(attrs or {})})

    def format_value(self, value):
        if isinstance(value, Decimal):
            value = f"{value.normalize():f}"
        return super().format_value(value)


class StyledFormMixin:
    """Класи Bootstrap для полів, щоб не повторювати їх у кожному віджеті."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect)):
                # CheckboxSelectMultiple теж походить від RadioSelect
                css = "form-check-input"
            elif isinstance(widget, forms.Select):
                css = "form-select"
            else:
                css = "form-control"
            widget.attrs["class"] = f"{css} {widget.attrs.get('class', '')}".strip()


def _refuse_duplicate_name(form, message):
    """Два однакові записи потім не розрізнити у списках вибору."""
    name = form.cleaned_data["name"].strip()
    same = type(form.instance).objects.filter(name__iexact=name)
    if same.exclude(pk=form.instance.pk).exists():
        raise ValidationError(message)
    return name


# ==============================================================================
# ОБ'ЄКТИ Й ЕТАПИ
# ==============================================================================


class ObjectForm(StyledFormMixin, forms.ModelForm):
    responsible_user = PersonChoiceField(
        queryset=User.objects.none(),
        required=False,
        label="Відповідальний менеджер",
        help_text="Отримує сповіщення про нові заявки. Без нього їх отримують усі менеджери.",
    )

    class Meta:
        model = Warehouse
        fields = ["name", "address", "budget_limit", "responsible_user"]
        labels = {"name": "Назва", "budget_limit": "Бюджет, грн"}
        help_texts = {"budget_limit": "0 означає, що бюджет не задано."}
        widgets = {"budget_limit": forms.NumberInput(attrs={"min": "0"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Уже призначену людину лишаємо у списку, навіть якщо вона більше не менеджер
        people = User.objects.filter(is_staff=True, is_active=True)
        if self.instance.responsible_user_id:
            people = people | User.objects.filter(pk=self.instance.responsible_user_id)
        self.fields["responsible_user"].queryset = people.order_by(
            "first_name", "username"
        )

    def clean_name(self):
        return _refuse_duplicate_name(self, "Об'єкт із такою назвою вже є.")

    def clean_budget_limit(self):
        budget = self.cleaned_data["budget_limit"]
        if budget < 0:
            raise ValidationError("Бюджет не може бути від'ємним.")
        return budget


class StageForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = ConstructionStage
        fields = ["name", "start_date", "end_date", "completed"]
        labels = {"name": "Назва етапу"}
        widgets = {
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "Кінець раніше за початок.")
        return data


class _RowForm(StyledFormMixin, forms.ModelForm):
    """Рядок «матеріал + число» для плану етапу й прайсу постачальника."""

    material = forms.ModelChoiceField(
        queryset=Material.objects.order_by("name"),
        label="Матеріал",
        widget=forms.Select(attrs={"class": "tom-select"}),
    )


class PlanRowForm(_RowForm):
    planned_quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=14,
        decimal_places=3,
        label="План",
        widget=QuantityInput(),
    )

    class Meta:
        model = StageLimit
        fields = ["material", "planned_quantity"]


class PriceRowForm(_RowForm):
    price = forms.DecimalField(
        min_value=Decimal("0.01"),
        max_digits=14,
        decimal_places=2,
        label="Ціна, грн",
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )

    class Meta:
        model = SupplierPrice
        fields = ["material", "price"]


PlanFormSet = inlineformset_factory(
    ConstructionStage, StageLimit, form=PlanRowForm, extra=1, can_delete=True
)
PriceFormSet = inlineformset_factory(
    Supplier, SupplierPrice, form=PriceRowForm, extra=1, can_delete=True
)


# ==============================================================================
# ДОВІДНИКИ
# ==============================================================================


class CategoryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name"]
        labels = {"name": "Назва"}

    def clean_name(self):
        return _refuse_duplicate_name(self, "Така категорія вже є.")


class SupplierForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ["name", "contact_person", "phone", "email", "address", "rating"]
        labels = {"name": "Назва"}
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def clean_name(self):
        return _refuse_duplicate_name(self, "Такий постачальник уже є.")


class MaterialForm(StyledFormMixin, forms.ModelForm):
    """Однакову назву відхиляє сама модель, щоб те саме правило діяло в адмінці."""

    class Meta:
        model = Material
        fields = [
            "name",
            "article",
            "category",
            "unit",
            "min_limit",
            "characteristics",
        ]
        labels = {
            "name": "Назва",
            "unit": "Одиниця виміру",
            "min_limit": "Мінімальний залишок",
        }
        help_texts = {
            "min_limit": "Коли на об'єкті лишиться стільки або менше, залишок стане критичним. "
            "0 означає не стежити.",
        }
        widgets = {
            "characteristics": forms.Textarea(attrs={"rows": 2}),
            "min_limit": QuantityInput(attrs={"min": "0"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.order_by("name")
        if self.instance.pk:
            self.fields[
                "unit"
            ].help_text = "Кількість у вже проведених операціях не перерахується."

    def clean_min_limit(self):
        limit = self.cleaned_data["min_limit"]
        if limit < 0:
            raise ValidationError("Мінімум не може бути від'ємним.")
        return limit


# ==============================================================================
# ЛЮДИ
# ==============================================================================


class PersonForm(StyledFormMixin, forms.ModelForm):
    """
    Обліковий запис разом із профілем. Ролі обмежує assignable_roles: зайвої ролі
    немає у списку, тож підмінений запит форма теж відхилить.
    """

    role = forms.ChoiceField(label="Роль", widget=forms.RadioSelect)
    warehouses = forms.ModelMultipleChoiceField(
        queryset=Warehouse.objects.order_by("name"),
        required=False,
        label="Об'єкти",
        widget=forms.CheckboxSelectMultiple,
        help_text="Прораб бачить лише вибрані об'єкти. Менеджер бачить усі, "
        "фінансист бачить звіти по всіх.",
    )
    phone = forms.CharField(max_length=20, required=False, label="Телефон")
    position = forms.CharField(max_length=100, required=False, label="Посада")

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "email"]
        labels = {
            "username": "Логін",
            "first_name": "Ім'я",
            "last_name": "Прізвище",
            "email": "Email",
        }
        help_texts = {
            "username": "Латинські літери, цифри та знаки @ . + - _",
            "email": "Сюди приходять сповіщення. Можна додати пізніше.",
        }

    field_order = [
        "first_name",
        "last_name",
        "username",
        "phone",
        "email",
        "position",
        "role",
        "warehouses",
    ]

    def __init__(self, *args, actor, **kwargs):
        person = kwargs.get("instance")
        if person:
            profile, _ = UserProfile.objects.get_or_create(user=person)
            kwargs["initial"] = {
                "role": user_role(person),
                "warehouses": list(profile.warehouses.values_list("pk", flat=True)),
                "phone": profile.phone,
                "position": profile.position,
            }
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        self.fields["username"].widget.attrs.pop("autofocus", None)
        self.fields["username"].widget.attrs["autocapitalize"] = "none"
        self.fields["role"].choices = [
            (role, ROLE_LABELS[role]) for role in assignable_roles(actor)
        ]

    def clean_username(self):
        username = self.cleaned_data["username"]
        same = User.objects.filter(username__iexact=username)
        if same.exclude(pk=self.instance.pk).exists():
            raise ValidationError("Такий логін уже зайнято.")
        return username

    def save(self, commit=True):
        person = super().save(commit=False)
        if "role" in self.changed_data:
            set_role(person, self.cleaned_data["role"])
        else:
            person.save()
        profile, _ = UserProfile.objects.get_or_create(user=person)
        profile.phone = self.cleaned_data["phone"]
        profile.position = self.cleaned_data["position"]
        profile.save()
        profile.warehouses.set(self.cleaned_data["warehouses"])
        return person
