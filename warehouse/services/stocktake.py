"""
Інвентаризація: приводить облік складу до фактичної кількості.

Той самий механізм переносить початкові залишки з Excel: у файлі стоїть, скільки
товару лежить на складі зараз, і в облік іде лише різниця. Тому повторне
завантаження того самого файлу нічого не подвоює.

Надлишок проводиться як прихід (IN), нестача — як втрата (LOSS).
"""

import re
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import openpyxl
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from ..models import Material, Transaction, Warehouse
from ..templatetags.warehouse_math import qty as format_qty
from .pricing import refresh_material_price

ZERO = Decimal("0.000")
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_ROWS = 5000
MAX_NUMBER = Decimal("1e10")
HEADER_SEARCH_ROWS = 15


class StocktakeError(ValueError):
    """Файл чи дані не годяться, текст показуємо користувачу."""


class StockChanged(StocktakeError):
    """Поки перевіряли різницю, залишок змінила інша операція."""


# ==============================================================================
# ЧИТАННЯ ФАЙЛУ
# ==============================================================================


def _text(value):
    """Текст клітинки без зайвих пробілів. Число 100.0 (артикул) стає «100»."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = " ".join(str(value).split())
    # Апостроф, яким експорт захищає клітинки від формул
    if len(text) > 1 and text[0] == "'" and text[1] in "=+-@":
        text = text[1:]
    return text


def _key(text):
    """Для порівняння назв і одиниць: «Цемент  М400 » і «цемент м400» — те саме."""
    return " ".join(text.split()).casefold()


def parse_number(value, places):
    """
    Число ≥ 0 з клітинки або поля. None, якщо порожньо, ValueError, якщо це не число.
    Розуміє «1 234,5» і нерозривні пробіли.
    """
    if value is None or isinstance(value, bool):
        return None
    raw = re.sub(r"\s", "", str(value)).replace(",", ".")
    if not raw:
        return None
    try:
        number = Decimal(raw)
    except InvalidOperation:
        raise ValueError(value) from None
    if not number.is_finite() or not 0 <= number < MAX_NUMBER:
        raise ValueError(value)
    return number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _find_columns(rows):
    """
    Шукає рядок заголовків серед перших рядків: у робочих таблицях над ним часто
    стоїть назва фірми чи дата. Повертає (номер рядка, {поле: номер колонки}).
    """
    for index, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        columns = {}
        for position, cell in enumerate(row):
            title = _key(_text(cell))
            if not title:
                continue
            if title == "id":
                columns.setdefault("id", position)
            elif "обліком" in title:
                continue
            elif "артикул" in title or title.startswith("код"):
                columns.setdefault("article", position)
            elif any(w in title for w in ("назва", "найменування", "матеріал")):
                columns.setdefault("name", position)
            elif title.startswith("од"):
                columns.setdefault("unit", position)
            elif "ціна" in title:
                columns.setdefault("price", position)
            elif "факт" in title:
                columns["fact"] = position
            elif ("кількість" in title or "залишок" in title) and "мін" not in title:
                columns.setdefault("fact", position)
        if "name" in columns and "fact" in columns:
            return index, columns
    raise StocktakeError(
        "Не знайдено колонок «Назва» і «Кількість». Перевірте заголовки "
        "або завантажте бланк і заповніть його."
    )


class _Catalog:
    """Пошук матеріалу з файлу: за ID бланка, артикулом, а потім назвою."""

    def __init__(self):
        self.by_id, self.by_article, self.by_name = {}, {}, {}
        for material in Material.objects.all():
            self.by_id[str(material.pk)] = material
            if material.article:
                self.by_article[_key(material.article)] = material
            self.by_name.setdefault(_key(material.name), []).append(material)

    def find(self, pk, article, name):
        material = self.by_id.get(pk)
        # ID перевіряємо назвою: рядок могли переписати під інший матеріал
        if material and _key(material.name) == _key(name):
            return material
        if article and _key(article) in self.by_article:
            return self.by_article[_key(article)]
        same_name = self.by_name.get(_key(name), [])
        if len(same_name) > 1:
            raise StocktakeError(
                "у каталозі кілька матеріалів з такою назвою, додайте артикул"
            )
        return same_name[0] if same_name else None


def read_workbook(uploaded):
    """
    Читає файл Excel. Повертає (позиції, помилки, зауваження).
    Позиція: {material або new, fact, price}. Рядок без кількості пропускаємо:
    матеріал не рахували, а не «його нуль».
    """
    if not uploaded.name.lower().endswith(".xlsx"):
        raise StocktakeError(
            "Потрібен файл .xlsx. Старий .xls пересбережіть в Excel як .xlsx."
        )
    if uploaded.size > MAX_FILE_SIZE:
        raise StocktakeError("Файл більший за 5 МБ.")
    try:
        sheet = openpyxl.load_workbook(uploaded, data_only=True).active
        rows = list(sheet.iter_rows(values_only=True))
    except Exception:
        raise StocktakeError(
            "Не вдалося відкрити файл. Перевірте, що це таблиця Excel."
        ) from None

    header, columns = _find_columns(rows)
    body = rows[header + 1 :]
    if len(body) > MAX_ROWS:
        raise StocktakeError(f"У файлі понад {MAX_ROWS} рядків. Розділіть його.")

    catalog = _Catalog()
    entries, errors, notes, uncounted = {}, [], [], 0

    for number, row in enumerate(body, start=header + 2):

        def cell(field, row=row):
            position = columns.get(field)
            in_row = position is not None and position < len(row)
            return row[position] if in_row else None

        name, article, unit = (_text(cell(f)) for f in ("name", "article", "unit"))
        if not name:
            continue
        try:
            fact = parse_number(cell("fact"), 3)
            if fact is None:
                uncounted += 1
                continue
            # Ціна 0 або порожня означає, що ціни не знаємо
            price = parse_number(cell("price"), 2) or None
            material = catalog.find(_text(cell("id")), article, name)
            if material and unit and _key(unit) != _key(material.unit):
                raise StocktakeError(
                    f"у каталозі одиниця «{material.unit}», а у файлі «{unit}»"
                )
            if len(name) > 200 or len(article) > 50 or len(unit) > 20:
                raise StocktakeError("задовга назва, артикул або одиниця")
        except StocktakeError as e:
            errors.append(f"Рядок {number}, {name[:60]}: {e}.")
            continue
        except ValueError as e:
            errors.append(
                f"Рядок {number}, {name[:60]}: «{str(e)[:30]}» не схоже на число."
            )
            continue

        if material:
            key = material.pk
            entry = {"material": material}
        else:
            key = _key(article) if article else _key(name)
            entry = {"new": {"name": name, "article": article, "unit": unit or "шт"}}

        previous = entries.get(key)
        if previous:
            notes.append(f"Рядок {number}, {name[:60]}: додано до попереднього рядка.")
            price = _merged_price(previous["fact"], previous["price"], fact, price)
            fact += previous["fact"]
        entries[key] = {**(previous or entry), "fact": fact, "price": price}

    if uncounted:
        notes.append(f"Рядків без кількості пропущено: {uncounted}.")
    return list(entries.values()), errors, notes


def _merged_price(qty_a, price_a, qty_b, price_b):
    """Середня ціна двох партій. Якщо ціну однієї не знаємо, беремо відому."""
    if price_a is None or price_b is None or not qty_a + qty_b:
        return price_a or price_b
    total = qty_a * price_a + qty_b * price_b
    return (total / (qty_a + qty_b)).quantize(Decimal("0.01"), ROUND_HALF_UP)


# ==============================================================================
# ПОРІВНЯННЯ З ОБЛІКОМ
# ==============================================================================


def stock_by_material(warehouse, material_ids=None):
    """{material_id: залишок за обліком} на складі."""
    qs = Transaction.objects.filter(warehouse=warehouse)
    if material_ids is not None:
        qs = qs.filter(material_id__in=material_ids)
    rows = qs.values("material_id").annotate(
        came=Sum("quantity", filter=Q(transaction_type="IN")),
        left=Sum("quantity", filter=Q(transaction_type__in=["OUT", "LOSS"])),
    )
    return {r["material_id"]: (r["came"] or ZERO) - (r["left"] or ZERO) for r in rows}


def compare(warehouse, entries):
    """Доповнює позиції полями expected (за обліком), diff і value (сума різниці)."""
    stock = stock_by_material(
        warehouse, [e["material"].pk for e in entries if e.get("material")]
    )
    result = []
    for entry in entries:
        material = entry.get("material")
        expected = stock.get(material.pk, ZERO) if material else ZERO
        diff = entry["fact"] - expected
        average = (material.current_avg_price if material else None) or None
        # Ціна з файлу стосується лише того, що додаємо. Нестачу рахуємо за середньою
        price = (entry["price"] or average) if diff > 0 else average
        result.append(
            {
                **entry,
                "expected": expected,
                "diff": diff,
                "used_price": price,
                "value": None if price is None else diff * price,
            }
        )
    # Спершу те, на що варто глянути: нестачі, надлишки, потім збіги
    result.sort(key=lambda r: (r["diff"] == 0, r["diff"] > 0))
    return result


def summarize(rows):
    counts = Counter(
        "same" if r["diff"] == 0 else "surplus" if r["diff"] > 0 else "shortage"
        for r in rows
    )
    return {
        "same": counts["same"],
        "surplus": counts["surplus"],
        "shortage": counts["shortage"],
        "changes": counts["surplus"] + counts["shortage"],
        "new": sum(1 for r in rows if r.get("new")),
        "unpriced": sum(1 for r in rows if r["diff"] > 0 and r["used_price"] is None),
        "surplus_value": sum(r["value"] or 0 for r in rows if r["diff"] > 0),
        "shortage_value": -sum(r["value"] or 0 for r in rows if r["diff"] < 0),
    }


# ==============================================================================
# ПЕРЕДАЧА МІЖ КРОКАМИ «ПЕРЕВІРИТИ» І «ПРОВЕСТИ»
# ==============================================================================


def dump_rows(rows):
    """Позиції для прихованого поля форми. Збіги не передаємо, з ними нічого робити."""
    return [
        {
            "id": r["material"].pk if r.get("material") else None,
            "new": r.get("new"),
            "fact": str(r["fact"]),
            "price": None if r["price"] is None else str(r["price"]),
            "expected": str(r["expected"]),
        }
        for r in rows
        if r["diff"] != 0
    ]


def load_rows(data):
    """
    Зворотне до dump_rows. Дані прийшли з браузера, тому перевіряємо їх заново.
    expected лишається таким, яким його бачила людина.
    """
    broken = StocktakeError("Дані форми пошкоджено. Почніть перевірку заново.")
    if not isinstance(data, list) or not 0 < len(data) <= MAX_ROWS:
        raise broken
    try:
        materials = Material.objects.in_bulk([int(r["id"]) for r in data if r["id"]])
        entries, seen = [], set()
        for row in data:
            entry = {
                "fact": parse_number(row["fact"], 3),
                "price": parse_number(row["price"], 2) or None,
                # За обліком може бути й мінус
                "expected": Decimal(row["expected"]).quantize(ZERO),
            }
            if entry["fact"] is None:
                raise broken
            if row["id"]:
                entry["material"] = materials[int(row["id"])]
                key = entry["material"].pk
            else:
                new = {f: _text(row["new"][f]) for f in ("name", "article", "unit")}
                if not new["name"] or not new["unit"]:
                    raise broken
                if any(
                    len(new[f]) > limit
                    for f, limit in (("name", 200), ("article", 50), ("unit", 20))
                ):
                    raise broken
                entry["new"] = new
                key = _key(new["article"] or new["name"])
            if key in seen:
                raise broken
            seen.add(key)
            entries.append(entry)
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        raise broken from None
    return entries


# ==============================================================================
# ПРОВЕДЕННЯ
# ==============================================================================


def _resolve_new(entry):
    """Матеріал, який міг з'явитися в каталозі, поки людина перевіряла різницю."""
    new = entry["new"]
    query = Q(name__iexact=new["name"])
    if new["article"]:
        query |= Q(article__iexact=new["article"])
    return Material.objects.filter(query).first()


def refresh_entries(entries):
    """Позиції для повторної перевірки, коли облік змінився."""
    refreshed = []
    for entry in entries:
        entry = dict(entry)
        if entry.get("new"):
            existing = _resolve_new(entry)
            if existing:
                entry.pop("new")
                entry["material"] = existing
        elif entry.get("material"):
            entry["material"].refresh_from_db()
        refreshed.append(entry)
    return refreshed


@transaction.atomic
def apply_count(warehouse, entries, user, comment=""):
    """
    Проводить різницю між фактом і обліком. entries — результат load_rows.

    Якщо залишок хоч однієї позиції змінився після перевірки, не проводить нічого:
    різниця вже інша. Це ж захищає від подвійного натискання.
    Повертає (рядки з різницею, створені транзакції).
    """
    # Два однакові запити разом (подвійне натискання) не мають створити
    # новий матеріал двічі, тож інвентаризації складів ідуть по черзі
    list(Warehouse.objects.select_for_update().order_by("pk"))
    changed = [e["new"]["name"] for e in entries if e.get("new") and _resolve_new(e)]

    known = sorted(e["material"].pk for e in entries if e.get("material"))
    # Списання теж блокують матеріал, тож залишок не змінить паралельна витрата
    list(Material.objects.select_for_update().filter(pk__in=known).order_by("pk"))
    stock = stock_by_material(warehouse, known)
    changed += [
        e["material"].name
        for e in entries
        if e.get("material") and stock.get(e["material"].pk, ZERO) != e["expected"]
    ]
    if changed:
        names = ", ".join(changed[:5]) + (" та інші" if len(changed) > 5 else "")
        raise StockChanged(f"Поки ви перевіряли, залишок змінився: {names}.")

    for entry in entries:
        if entry.get("new"):
            new = entry["new"]
            entry["material"] = Material.objects.create(
                name=new["name"],
                article=new["article"] or None,
                unit=new["unit"],
                current_avg_price=entry["price"] or 0,
            )

    rows = [r for r in compare(warehouse, entries) if r["diff"] != 0]
    today = timezone.localdate()
    created = Transaction.objects.bulk_create(
        Transaction(
            transaction_type="IN" if r["diff"] > 0 else "LOSS",
            material=r["material"],
            warehouse=warehouse,
            quantity=abs(r["diff"]),
            price=r["used_price"] or 0,
            created_by=user,
            date=today,
            description=(
                f"Інвентаризація: за обліком {format_qty(r['expected'])}, "
                f"фактично {format_qty(r['fact'])}. {comment}"
            ).strip()[:255],
        )
        for r in rows
    )
    for r in rows:
        # За середньою ціною рахувати нічого: вона від цього не зміниться
        if (
            r["diff"] > 0
            and r["price"]
            and r["price"] != r["material"].current_avg_price
        ):
            refresh_material_price(r["material"])
    return rows, created
