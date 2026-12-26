"""
Остаточно видаляє з кошика транзакції, які пролежали там довше за N днів.

    python manage.py cleanup_transactions --days=365            # лише показати
    python manage.py cleanup_transactions --days=365 --confirm  # видалити

Живих транзакцій команда не чіпає, хоч би якими старими вони були: залишок на
складі — це сума всіх рухів, і без старих приходів він став би неправильним.
"""

import logging
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from warehouse.models import Transaction

logger = logging.getLogger("warehouse")


class Command(BaseCommand):
    help = "Очищає кошик транзакцій. Залишки на складах не змінюються."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=365,
            help="Скільки днів транзакція має пролежати в кошику (типово 365).",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Справді видалити. Без цього команда лише показує кількість.",
        )

    def handle(self, *args, **options):
        if options["days"] < 1:
            raise CommandError("--days має бути не менше 1.")
        cutoff = timezone.now() - timedelta(days=options["days"])
        old = Transaction.all_objects.filter(is_deleted=True, deleted_at__lt=cutoff)

        # Переміщення видаляємо лише цілком: друга половина може ще бути живою
        # або потрапити в кошик пізніше
        fresh_groups = (
            Transaction.all_objects.filter(transfer_group_id__isnull=False)
            .exclude(pk__in=old.values("pk"))
            .values("transfer_group_id")
        )
        old = old.exclude(transfer_group_id__in=fresh_groups)

        count = old.count()
        if not options["confirm"]:
            self.stdout.write(
                f"У кошику {count} транзакцій, видалених до {cutoff:%d.%m.%Y}. "
                "Щоб видалити їх назавжди, додайте --confirm."
            )
            return
        old.delete()
        logger.info("cleanup_transactions: %d rows purged from trash", count)
        self.stdout.write(self.style.SUCCESS(f"Видалено назавжди: {count}."))
