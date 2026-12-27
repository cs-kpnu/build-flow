"""
Перераховує середні ціни матеріалів за тим, що справді лежить на складах.

    python manage.py recalculate_prices            # лише показати, що зміниться
    python manage.py recalculate_prices --confirm  # записати

Нові операції перераховують ціну самі. Команда потрібна один раз після оновлення, щоб
ціни, пораховані раніше, теж стали правильними.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from warehouse.models import Material
from warehouse.services.pricing import preview_material, refresh_material_price


class Command(BaseCommand):
    help = "Перераховує середні ціни. Кількість на складах не змінюється."

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Справді записати. Без цього команда лише показує зміни.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        value_before = value_after = Decimal("0")
        changed = unpriced_count = 0
        for material in Material.objects.order_by("name"):
            old = material.current_avg_price
            price, unpriced = preview_material(material)
            new = old if price is None else price
            stock = max(material.total_stock, Decimal("0"))
            value_before += stock * old
            value_after += stock * new
            unpriced_here = sum(len(pks) for pks in unpriced.values())
            unpriced_count += unpriced_here
            if new != old or unpriced_here:
                changed += 1
                line = f"{material.name}: {old} → {new} грн"
                if unpriced_here:
                    line += f", операцій по 0 грн: {unpriced_here}"
                self.stdout.write(line)
                if options["confirm"]:
                    refresh_material_price(material)

        self.stdout.write(
            f"Матеріалів зі змінами: {changed}. Списань і переміщень, які отримають "
            f"ціну: {unpriced_count}. Вартість складу: {value_before:.2f} → "
            f"{value_after:.2f} грн."
        )
        if options["confirm"]:
            self.stdout.write(self.style.SUCCESS("Записано."))
        elif changed:
            self.stdout.write("Нічого не змінено. Щоб записати, додайте --confirm.")
