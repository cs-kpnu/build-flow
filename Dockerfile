FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# pg_dump і pg_restore для резервних копій (manage.py backup)
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

# Статику збираємо під час збірки образу. Ключ і пароль тут лише для цієї команди
# (до бази вона не звертається), справжні передаються під час запуску контейнера.
RUN DJANGO_ENV=production \
    DJANGO_SECRET_KEY=build-only \
    DJANGO_ALLOWED_HOSTS=localhost \
    DB_PASSWORD=build-only \
    python manage.py collectstatic --noinput

RUN useradd --create-home appuser && chown -R appuser /app
USER appuser

EXPOSE 8000

CMD ["gunicorn", "construction_crm.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]
