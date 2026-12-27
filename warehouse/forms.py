from django import forms
from django.contrib.auth.models import User
from django.forms import inlineformset_factory
from django.core.exceptions import ValidationError
from django.db.models import Sum
from datetime import timedelta
from decimal import Decimal
from django.urls import reverse
from django.utils import timezone

from .models import (
    Transaction,
    Order,
    OrderItem,
    OrderComment,
    UserProfile,
    Warehouse,
    Category,
    ConstructionStage,
    Material,
)
from .services.inventory import has_own_price


# ==============================================================================
# FILE UPLOAD VALIDATORS
# ==============================================================================

# Максимальний розмір файлу: 10 MB
MAX_UPLOAD_SIZE_MB = 10
MAX_UPLOAD_SIZE = MAX_UPLOAD_SIZE_MB * 1024 * 1024

# Дозволені розширення для зображень
ALLOWED_IMAGE_EXTENSIONS = ["jpg", "jpeg", "png", "gif", "webp"]


def validate_file_size(file):
    """Валідатор розміру файлу."""
    if file and hasattr(file, "size"):
        if file.size > MAX_UPLOAD_SIZE:
            raise ValidationError(
                f"Файл занадто великий. Максимальний розмір: {MAX_UPLOAD_SIZE_MB} MB. "
                f"Ваш файл: {file.size / (1024 * 1024):.1f} MB"
            )


def validate_image_file(file):
    """Валідатор для зображень (розмір + розширення + реальний вміст через Pillow)."""
    if file:
        validate_file_size(file)
        # Перевірка розширення
        ext = file.name.split(".")[-1].lower() if "." in file.name else ""
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            raise ValidationError(
                f"Недозволений тип файлу. Дозволені: {', '.join(ALLOWED_IMAGE_EXTENSIONS)}"
            )
        # Перевірка реального вмісту файлу через Pillow (захист від rename-атак)
        try:
            from PIL import Image

            file.seek(0)
            # Перелік форматів не дає підсунути рідкісний формат під назвою .jpg
            img = Image.open(file, formats=["JPEG", "PNG", "GIF", "WEBP"])
            img.verify()
            file.seek(0)
        except Exception as exc:
            raise ValidationError(
                "Файл не є дійсним зображенням або має пошкоджений вміст."
            ) from exc


# ==============================================================================
# 1. ФОРМИ ТРАНЗАКЦІЙ (INVENTORY MOVEMENT)
# ==============================================================================


def validate_operation_date(value):
    """Одна зайва цифра в році ховала операцію від усіх звітів за період."""
    today = timezone.localdate()
    if value > today:
        raise ValidationError("Дата ще не настала. Перевірте її.")
    if value < today - timedelta(days=366):
        raise ValidationError("Дата старша за рік. Перевірте її.")


class TransactionForm(forms.ModelForm):
    """
    Форма для ручного створення транзакцій (Списання, Прихід, Втрати).
    Використовується на сторінці /transaction/add/
    """

    TYPE_CHOICES = [
        ("OUT", "🛠️ Витрата на роботи"),
        ("LOSS", "🗑️ Бій / Псування / Втрата"),
        ("IN", "🟢 Прихід (Коригування/Залишок)"),
    ]

    transaction_type = forms.ChoiceField(
        choices=TYPE_CHOICES,
        label="Що відбувається?",
        widget=forms.Select(attrs={"class": "form-select", "id": "type-select"}),
    )

    # Явне визначення поля матеріалу для гарантованого завантаження списку
    material = forms.ModelChoiceField(
        queryset=Material.objects.all().order_by("name"),
        label="Матеріал",
        widget=forms.Select(attrs={"class": "form-select tom-select"}),
    )

    # Використовуємо DecimalField для точності
    quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=14,
        decimal_places=3,
        label="Кількість",
        widget=forms.NumberInput(
            attrs={"step": "0.001", "class": "form-control", "inputmode": "decimal"}
        ),
    )

    # Лише для приходу. Порожня ціна означає, що її поки не знають
    price = forms.DecimalField(
        required=False,
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        label="Ціна за одиницю, грн",
        widget=forms.NumberInput(
            attrs={"step": "0.01", "class": "form-control", "inputmode": "decimal"}
        ),
    )

    # Порожня дата означає сьогодні
    date = forms.DateField(
        required=False, validators=[validate_operation_date], label="Дата операції"
    )

    # Етап робіт для списання. Шаблон малює свій <select name="stage">, а без цього
    # поля форма відкидала вибраний етап, і списання не потрапляли у звіти план/факт.
    stage = forms.ModelChoiceField(
        queryset=ConstructionStage.objects.all(),
        required=False,
        label="Етап робіт",
    )

    class Meta:
        model = Transaction
        fields = [
            "transaction_type",
            "warehouse",
            "material",
            "quantity",
            "description",
            "photo",
        ]
        widgets = {
            "warehouse": forms.Select(attrs={"class": "form-select"}),
            "description": forms.Textarea(
                attrs={"rows": 2, "class": "form-control", "placeholder": "Коментар..."}
            ),
            "photo": forms.FileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
        }

    def clean_photo(self):
        """Валідація фото транзакції."""
        photo = self.cleaned_data.get("photo")
        if photo:
            validate_image_file(photo)
        return photo

    def clean(self):
        cleaned_data = super().clean()
        t_type = cleaned_data.get("transaction_type")
        qty = cleaned_data.get("quantity")
        material = cleaned_data.get("material")
        warehouse = cleaned_data.get("warehouse")

        stage = cleaned_data.get("stage")
        if stage:
            if t_type != "OUT":
                # Етап має сенс лише для витрати на роботи
                cleaned_data["stage"] = None
            elif warehouse and stage.warehouse_id != warehouse.id:
                self.add_error("stage", "Етап належить іншому об'єкту.")

        # Валідація залишків при списанні
        if t_type in ["OUT", "LOSS"] and qty and material and warehouse:
            in_qty = Transaction.objects.filter(
                material=material, warehouse=warehouse, transaction_type="IN"
            ).aggregate(s=Sum("quantity"))["s"] or Decimal("0")

            out_loss_qty = Transaction.objects.filter(
                material=material,
                warehouse=warehouse,
                transaction_type__in=["OUT", "LOSS"],
            ).aggregate(s=Sum("quantity"))["s"] or Decimal("0")

            current_stock = in_qty - out_loss_qty

            if qty > current_stock:
                raise ValidationError(
                    f"Недостатньо товару на складі! Доступно: {current_stock} {material.unit}"
                )

        return cleaned_data


class TransactionCorrectionForm(forms.ModelForm):
    """
    Виправлення вже проведеної операції. Матеріал, склад і тип не змінюються, а ціна є
    лише в приході без заявки.
    """

    price = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        label="Ціна за одиницю, грн",
        widget=forms.NumberInput(
            attrs={"step": "0.01", "class": "form-control", "inputmode": "decimal"}
        ),
    )

    quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=14,
        decimal_places=3,
        label="Кількість",
        widget=forms.NumberInput(
            attrs={
                "step": "0.001",
                "class": "form-control form-control-lg",
                "inputmode": "decimal",
            }
        ),
    )
    reason = forms.CharField(
        required=False,
        max_length=200,
        label="Причина",
        widget=forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
    )

    class Meta:
        model = Transaction
        fields = ["quantity", "price", "date"]
        widgets = {
            "date": forms.DateInput(
                format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_own_price(self.instance):
            del self.fields["price"]

    def clean_date(self):
        date = self.cleaned_data["date"]
        # Стару операцію можна виправляти, не змінюючи її дати
        if date != self.instance.date:
            validate_operation_date(date)
        return date


# ==============================================================================
# 2. ФОРМИ ЗАЯВОК (ORDERS)
# ==============================================================================


class OrderForm(forms.ModelForm):
    """Форма створення/редагування самої заявки (шапка)"""

    class Meta:
        model = Order
        fields = ["warehouse", "priority", "expected_date", "note", "request_photo"]
        widgets = {
            "warehouse": forms.Select(attrs={"class": "form-select"}),
            "priority": forms.Select(attrs={"class": "form-select"}),
            # Без цього формату браузер показує порожню дату, і збереження її стирало
            "expected_date": forms.DateInput(
                format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}
            ),
            "note": forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
            "request_photo": forms.FileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        self._form_user = user  # зберігаємо для clean_warehouse
        super().__init__(*args, **kwargs)

        # Для прораба (не staff) - обмежуємо тільки його складами
        if user and not user.is_staff:
            if hasattr(user, "profile") and user.profile.warehouses.exists():
                self.fields["warehouse"].queryset = user.profile.warehouses.all()
            else:
                # Якщо у прораба немає призначених складів - порожній список
                self.fields["warehouse"].queryset = Warehouse.objects.none()

            # Один об'єкт обирати не треба
            warehouses = list(self.fields["warehouse"].queryset[:2])
            if len(warehouses) == 1 and not self.instance.pk:
                self.initial["warehouse"] = warehouses[0].pk

        # Прийнятий товар уже лежить на цьому об'єкті
        if (
            self.instance.pk
            and self.instance.items.filter(quantity_fact__gt=0).exists()
        ):
            self.fields["warehouse"].disabled = True

    def clean_warehouse(self):
        """Явна перевірка доступу до складу (захист від IDOR через підміну POST-параметра)."""
        warehouse = self.cleaned_data.get("warehouse")
        user = self._form_user
        if user and not user.is_staff and warehouse:
            if (
                not hasattr(user, "profile")
                or not user.profile.warehouses.filter(pk=warehouse.pk).exists()
            ):
                raise ValidationError("У вас немає доступу до цього складу.")
        return warehouse

    def clean_request_photo(self):
        """Валідація фото заявки."""
        photo = self.cleaned_data.get("request_photo")
        # Уже збережене фото перевіряли, коли його завантажували
        if photo and "request_photo" in self.changed_data:
            validate_image_file(photo)
        return photo


class OrderItemForm(forms.ModelForm):
    """Форма одного рядка заявки (Матеріал + Кількість)"""

    material = forms.ModelChoiceField(
        queryset=Material.objects.all().order_by("name"),
        widget=forms.Select(
            attrs={"class": "form-select tom-select"}
        ),  # Клас для TomSelect JS
    )
    quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=14,
        decimal_places=3,
        widget=forms.NumberInput(
            attrs={"step": "0.001", "class": "form-control", "inputmode": "decimal"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Додаємо URL для AJAX пошуку матеріалів
        self.fields["material"].widget.attrs.update(
            {
                "data-ajax-url": reverse("ajax_materials"),
                "data-no-results": "Не знайдено. Напишіть назву в примітці",
            }
        )

        if self.instance.pk and self.instance.quantity_fact:
            self.fields["material"].disabled = True

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        received = self.instance.quantity_fact if self.instance.pk else 0
        if "quantity" in self.changed_data and quantity < (received or 0):
            raise ValidationError(
                f"Уже прийнято {received.normalize():f}. Менше замовити не можна."
            )
        return quantity

    def save(self, commit=True):
        # Ціна й постачальник стосувалися попереднього матеріалу
        if self.instance.pk and "material" in self.changed_data:
            self.instance.supplier = None
            self.instance.supplier_price = None
        return super().save(commit)

    class Meta:
        model = OrderItem
        fields = ["material", "quantity"]


def order_is_empty(form, formset):
    """
    Заявка без матеріалів, примітки й фото нічого не каже менеджеру. Матеріалу може
    не бути в каталозі, тому примітки або фото достатньо.
    """
    has_items = any(
        f.cleaned_data.get("material") and not f.cleaned_data.get("DELETE")
        for f in formset.forms
    )
    data = form.cleaned_data
    return not (has_items or data.get("note", "").strip() or data.get("request_photo"))


EMPTY_ORDER_ERROR = "Додайте матеріал або опишіть у примітці, що потрібно."


class BaseOrderItemFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        for form in self.deleted_forms:
            if form.instance.pk and form.instance.quantity_fact:
                raise ValidationError(
                    f"{form.instance.material.name}: частину вже прийнято на склад, "
                    "прибрати цей матеріал із заявки не можна."
                )


# FormSet для редагування списку товарів у заявці
OrderItemFormSet = inlineformset_factory(
    Order,
    OrderItem,
    form=OrderItemForm,
    formset=BaseOrderItemFormSet,
    extra=1,
    can_delete=True,
)


class OrderCommentForm(forms.ModelForm):
    """Форма додавання коментаря до заявки"""

    class Meta:
        model = OrderComment
        fields = ["text"]
        widgets = {
            "text": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Написати повідомлення...",
                }
            )
        }


# ==============================================================================
# 3. ФОРМИ ПРОФІЛЮ
# ==============================================================================


class UserUpdateForm(forms.ModelForm):
    """Редагування основних даних користувача (User)"""

    email = forms.EmailField()

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email"]
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "form-control"}),
            "last_name": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
        }


class ProfileUpdateForm(forms.ModelForm):
    """Редагування розширених даних профілю (UserProfile)"""

    class Meta:
        model = UserProfile
        fields = ["phone", "photo", "position", "telegram_chat_id"]
        widgets = {
            "phone": forms.TextInput(attrs={"class": "form-control"}),
            "position": forms.TextInput(attrs={"class": "form-control"}),
            "photo": forms.FileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "telegram_chat_id": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "напр. 123456789 — дізнайтесь у @userinfobot",
                }
            ),
        }

    def clean_photo(self):
        """Валідація фото профілю."""
        photo = self.cleaned_data.get("photo")
        if photo:
            validate_image_file(photo)
        return photo


# ==============================================================================
# 4. ФОРМИ ЗВІТІВ (ФІЛЬТРИ)
# ==============================================================================


class PeriodReportForm(forms.Form):
    """
    Форма фільтрації для оборотної відомості та інших звітів.
    """

    start_date = forms.DateField(
        label="З дати",
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    end_date = forms.DateField(
        label="По дату",
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    warehouse = forms.ModelChoiceField(
        queryset=Warehouse.objects.all(),
        required=False,
        label="Склад",
        widget=forms.Select(attrs={"class": "form-select"}),
        empty_label="-- Всі склади --",
    )
    category = forms.ModelChoiceField(
        queryset=Category.objects.all(),
        required=False,
        label="Категорія",
        widget=forms.Select(attrs={"class": "form-select"}),
        empty_label="-- Всі категорії --",
    )
