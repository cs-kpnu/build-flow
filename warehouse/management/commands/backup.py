"""
Резервна копія бази даних, а за потреби й завантажених фото.

    python manage.py backup                 # база
    python manage.py backup --with-media    # база й фото
    python manage.py backup --keep=30       # скільки останніх копій лишати

Файли лягають у BACKUP_DIR. Потрібна програма pg_dump, не старіша за сервер бази.
Як відновити базу з копії, описано в README.
"""

import os
import shutil
import subprocess
import tarfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Створює резервну копію бази (і фото з --with-media)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--with-media", action="store_true", help="Додати завантажені фото."
        )
        parser.add_argument(
            "--keep",
            type=int,
            default=14,
            help="Скільки останніх копій кожного виду лишати (типово 14).",
        )

    def handle(self, *args, **options):
        if options["keep"] < 1:
            raise CommandError("--keep має бути не менше 1.")
        folder = Path(settings.BACKUP_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = timezone.localtime().strftime("%Y-%m-%d_%H%M%S")

        self._save(folder / f"db_{stamp}.dump", self._dump_database)
        if options["with_media"]:
            self._save(folder / f"media_{stamp}.tar.gz", self._pack_media)

        # Старі копії прибираємо лише після вдалої нової
        self._drop_old(folder, "db_*.dump", options["keep"])
        self._drop_old(folder, "media_*.tar.gz", options["keep"])

    def _save(self, target, write):
        """Пише в тимчасовий файл, щоб обірвана копія не виглядала як справжня."""
        partial = target.with_name(target.name + ".part")
        try:
            # У копії паролі й дані людей: читати її може лише власник
            os.close(os.open(partial, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600))
            write(partial)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        size = target.stat().st_size / 1024 / 1024
        self.stdout.write(self.style.SUCCESS(f"{target} ({size:.1f} МБ)"))

    def _dump_database(self, path):
        db = settings.DATABASES["default"]
        if "postgresql" not in db["ENGINE"]:
            raise CommandError("Копіювання працює лише з PostgreSQL.")
        pg_dump = shutil.which("pg_dump")
        if not pg_dump:
            raise CommandError(
                "Не знайдено pg_dump. Встановіть клієнт PostgreSQL "
                "(postgresql-client) і додайте його в PATH."
            )
        command = [pg_dump, "--format=custom", "--no-owner", f"--file={path}"]
        for option, value in (
            ("--host", db.get("HOST")),
            ("--port", db.get("PORT")),
            ("--username", db.get("USER")),
        ):
            if value:
                command.append(f"{option}={value}")
        command.append(f"--dbname={db['NAME']}")
        # Пароль передаємо через середовище: аргументи видно в списку процесів
        env = {**os.environ, "PGPASSWORD": str(db.get("PASSWORD") or "")}
        result = subprocess.run(
            command, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL
        )
        if result.returncode:
            raise CommandError(f"pg_dump не спрацював: {result.stderr.strip()}")

    def _pack_media(self, path):
        media = Path(settings.MEDIA_ROOT)
        with tarfile.open(path, "w:gz") as archive:
            if media.exists():
                archive.add(media, arcname="media")

    def _drop_old(self, folder, pattern, keep):
        # Дата в назві, тому за алфавітом — це й за часом
        for old in sorted(folder.glob(pattern), reverse=True)[keep:]:
            old.unlink()
            self.stdout.write(f"Прибрано стару копію {old.name}")
