from django.apps import AppConfig


class WarehouseConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "warehouse"

    def ready(self):
        # Підключає обробники сигналів (сповіщення, кеш, аудит входів)
        import warehouse.signals  # noqa: F401
