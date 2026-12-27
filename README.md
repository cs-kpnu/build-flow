<div align="center">

# Budsklad ERP

**Система управління закупівлями та складом для будівельних компаній**

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![Django](https://img.shields.io/badge/Django-5.0-092E20?style=flat-square&logo=django&logoColor=white)](https://djangoproject.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-14+-4169E1?style=flat-square&logo=postgresql&logoColor=white)](https://postgresql.org)
[![Bootstrap](https://img.shields.io/badge/Bootstrap-5-7952B3?style=flat-square&logo=bootstrap&logoColor=white)](https://getbootstrap.com)
[![Tests](https://github.com/cs-kpnu/build-flow/actions/workflows/tests.yml/badge.svg)](https://github.com/cs-kpnu/build-flow/actions/workflows/tests.yml)
[![Coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fcs-kpnu%2Fbuild-flow%2Fbadges%2Fcoverage.json&style=flat-square)](https://github.com/cs-kpnu/build-flow/actions/workflows/tests.yml)
![License](https://img.shields.io/badge/License-Proprietary-red?style=flat-square)

Повний цикл від заявки на матеріали до їх списання на об'єкті —\
без Excel-таблиць, без дзвінків, без втрат.

[Швидкий старт](#-швидкий-старт) · [Архітектура](#-архітектура) · [API](#-api-endpoints) · [Деплой](#-production-deployment)

</div>

---

## Зміст

- [Про проект](#про-проект)
- [Можливості](#можливості)
- [Скріншоти](#скріншоти)
- [Технічний стек](#технічний-стек)
- [Швидкий старт](#швидкий-старт)
- [Конфігурація](#конфігурація)
- [Архітектура](#архітектура)
- [Моделі даних](#моделі-даних)
- [Ролі користувачів](#ролі-користувачів)
- [Management Commands](#management-commands)
- [API Endpoints](#api-endpoints)
- [Production Deployment](#production-deployment)
- [Тестування](#тестування)
- [Безпека](#безпека)

---

## Про проект

Budsklad ERP автоматизує матеріальний облік на будівельному підприємстві: прораб створює заявку з телефону, менеджер погоджує в один клік, система відстежує вантаж і списує матеріали на потрібний етап будівництва. Повна прозорість витрат без зайвих дзвінків та паперів.

**Що вирішує система:**

| Проблема | Рішення |
|----------|---------|
| Заявки через Viber/Telegram — губляться | Єдиний журнал заявок зі статусами та сповіщеннями |
| Не зрозуміло що де лежить на складі | Залишки в реальному часі по кожному об'єкту |
| Прораб списав більше ніж привезли | Транзакції прив'язані до накладних + QR-сканер |
| Excel-звіти вручну щомісяця | Автоматичні звіти + експорт в Excel |
| Хто і коли що змінив — невідомо | Поле-рівневий audit log на кожну зміну |

---

## Можливості

### Управління заявками
- Створення заявок на закупівлю з мобільного
- Багаторівневе погодження: прораб → менеджер → логіст
- Автоматичне розділення заявки по постачальниках
- Статуси: `нова` → `погоджена` → `в закупівлі` → `в дорозі` → `прийнята`
- Email та Telegram сповіщення про нову заявку, зміну статусу й коментарі
- М'яке видалення (кошик) — заявки та транзакції не втрачаються
- Коментарі та чат всередині заявки
- Прикріплення фото (великі зменшуються в телефоні перед відправкою)

### Складський облік
- Залишки по кожному складу / об'єкту в реальному часі
- Типи транзакцій: прихід, списання, втрати, переміщення між складами
- Автоматичний розрахунок середньозваженої собівартості
- Повна історія руху кожного матеріалу
- QR / штрих-код сканер при прийомі товару
- Номер ТТН і фото накладної в кожній прийнятій поставці
- Масовий імпорт матеріалів через Excel (.xlsx)
- Перенесення початкових залишків з Excel та інвентаризація з переглядом різниці

### Аудит та прозорість
- Поле-рівневий audit log: фіксує старе та нове значення кожного поля
- Логування IP, користувача, часу на кожну зміну
- Відстеження невдалих спроб входу

### Аналітика
- Залишки по складах
- Оборотна відомість
- Списання та втрати в розрізі об'єктів
- Рейтинг постачальників
- Аналіз витрат по бетону, арматурі, механізмах
- Фінансові звіти з експортом в Excel

---

## Скріншоти

Знімки зроблено на демо-даних з `python manage.py seed_data` (усі склади, матеріали й люди вигадані).

| Вхід | Панель менеджера |
|------|------------------|
| ![Вхід](docs/screenshots/01_login.png) | ![Панель менеджера](docs/screenshots/02_manager_dashboard.png) |

| Журнал заявок | Картка заявки |
|---------------|---------------|
| ![Журнал заявок](docs/screenshots/03_order_list.png) | ![Картка заявки](docs/screenshots/04_order_detail.png) |

| Склад: залишки та історія руху | Зведення по проєкту |
|--------------------------------|---------------------|
| ![Склад](docs/screenshots/05_warehouse_stock.png) | ![Зведення по проєкту](docs/screenshots/06_project_dashboard.png) |

**Мобільний вигляд прораба** (склад на телефоні):

<img src="docs/screenshots/08_mobile_foreman.png" alt="Мобільний вигляд прораба" width="320">

Щоб оновити знімки: запустіть сервер з даними `seed_data`, потім
`pip install playwright && python -m playwright install chromium && python scripts/take_screenshots.py`.

---

## Технічний стек

| Шар | Технологія | Призначення |
|-----|-----------|-------------|
| Backend | Django 5.0, Python 3.11+ | Бізнес-логіка, ORM, Auth |
| Database | PostgreSQL 14+ | Основне сховище даних |
| Cache | Redis / LocMem (dev) | Кешування lookups, rate limiting |
| Frontend | Bootstrap 5, Vanilla JS | UI, адаптивна верстка |
| Charts | Chart.js | Аналітичні дашборди |
| QR | qrcodejs + html5-qrcode | Генерація та сканування QR кодів (у браузері) |
| Static Files | WhiteNoise | Роздача статики без nginx |
| WSGI | Gunicorn | Production-сервер |
| Images | Pillow | Обробка фото-вкладень |
| Excel | openpyxl | Генерація звітів та імпорт |
| Notifications | Django mail + Telegram Bot API | Email та Telegram сповіщення у фоні після коміту транзакції |
| Config | python-dotenv | Управління оточенням |

---

## Швидкий старт

### Передумови

- Python 3.11+
- PostgreSQL 14+
- Git
- Redis (опційно, для кешування; у dev режимі використовується LocMemCache)

### Встановлення

```bash
# 1. Клонування репозиторію
git clone https://github.com/cs-kpnu/build-flow.git
cd build-flow

# 2. Віртуальне оточення
python -m venv venv
source venv/bin/activate        # Linux / macOS
# venv\Scripts\activate         # Windows

# 3. Залежності
pip install -r requirements.txt

# 4. Конфігурація середовища
cp .env.example .env
# Відредагуйте .env: встановіть DB_PASSWORD та DJANGO_SECRET_KEY
```

### Запуск бази та міграцій

```bash
# Створіть БД (якщо ще не існує)
createdb warehouse_db

# Застосуйте міграції
python manage.py migrate

# Ініціалізація ролей та прав доступу
python manage.py init_rbac

# Завантажте демо-дані (опційно)
python manage.py seed_data
```

### Запуск сервера

```bash
python manage.py runserver
```

Відкрийте [http://127.0.0.1:8000](http://127.0.0.1:8000)

> **Стандартний обліковий запис після seed_data:**
> Логін та пароль вказані у виводі команди `seed_data`.

### Запуск через Docker

Потрібен лише Docker. PostgreSQL піднімається в окремому контейнері, міграції застосовуються автоматично.

```bash
docker compose up --build

# В іншому терміналі
docker compose exec web python manage.py init_rbac
docker compose exec web python manage.py createsuperuser
```

Відкрийте [http://localhost:8000](http://localhost:8000)

---

## Конфігурація

Всі налаштування передаються через файл `.env`. Скопіюйте `.env.example` і заповніть потрібні значення.

```dotenv
# ── Середовище ────────────────────────────────────────────
DJANGO_ENV=development          # development | production
DJANGO_DEBUG=True
DJANGO_SECRET_KEY=your-secret-key-here
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost

# ── База даних ────────────────────────────────────────────
DB_ENGINE=django.db.backends.postgresql
DB_NAME=warehouse_db
DB_USER=postgres
DB_PASSWORD=your-db-password
DB_HOST=localhost
DB_PORT=5432

# ── Кеш ──────────────────────────────────────────────────
# Dev: LocMemCache (за замовчуванням, нічого не потрібно)
# Prod: Redis (потрібен пакет: pip install redis)
# CACHE_BACKEND=django.core.cache.backends.redis.RedisCache
# CACHE_LOCATION=redis://127.0.0.1:6379/1

# ── Email (production) ────────────────────────────────────
# EMAIL_HOST=smtp.gmail.com
# EMAIL_PORT=587
# EMAIL_USE_TLS=True
# EMAIL_HOST_USER=your@email.com
# EMAIL_HOST_PASSWORD=app-password

# ── Telegram сповіщення ───────────────────────────────────
# TELEGRAM_BOT_TOKEN=your-bot-token
# Chat ID кожен користувач вписує у своєму профілі й один раз пише боту

# ── Безпека (production) ──────────────────────────────────
DJANGO_SECURE_SSL_REDIRECT=False
DJANGO_SECURE_HSTS_SECONDS=0
# DJANGO_CSP_REPORT_ONLY=False
# DJANGO_CSP_EXTRA=

# ── Логування ─────────────────────────────────────────────
DJANGO_LOG_LEVEL=DEBUG          # DEBUG | INFO | WARNING | ERROR
```

Згенерувати `DJANGO_SECRET_KEY`:

```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

---

## Архітектура

Докладний опис шарів, моделі даних, статусів заявки й моделі доступу з діаграмами: [docs/architecture.md](docs/architecture.md).

```
construction_crm/              # Django project (конфігурація)
├── settings.py                # Environment-aware налаштування
├── urls.py                    # Кореневий URL-роутинг + /health/
└── wsgi.py                    # WSGI application

warehouse/                     # Основний застосунок
├── models.py                  # Моделі: Order, Material, Transaction, …
├── forms.py                   # Форми з валідацією
├── decorators.py              # @staff_required, @rate_limit
├── middleware.py              # CSPMiddleware (Content-Security-Policy)
├── signals.py                 # Audit log, сповіщення при зміні статусу
├── services/
│   ├── inventory.py           # Бізнес-логіка складу (batch bulk_create)
│   ├── notifications.py       # Email + Telegram сповіщення
│   └── excel_utils.py         # Централізована генерація Excel звітів
├── views/
│   ├── auth.py                # Rate-limited login (10 спроб / 5 хв)
│   ├── general.py             # Dashboard, профіль
│   ├── manager.py             # Менеджерський розділ
│   ├── orders.py              # CRUD заявок, QR-сканер, Excel-імпорт
│   ├── transactions.py        # Складські операції
│   ├── reports.py             # Звіти та аналітика
│   ├── concrete_analytics.py  # Аналіз витрат по бетону
│   ├── rebar_analytics.py     # Аналіз по арматурі
│   ├── mechanisms_analytics.py# Аналіз по механізмах
│   └── utils.py               # Хелпери, AJAX-ендпоінти
├── management/commands/
│   ├── seed_data.py           # Генерація демо-даних
│   ├── init_rbac.py           # Ініціалізація ролей та прав доступу
│   ├── cleanup_transactions.py# Очищення кошика транзакцій
│   ├── recalculate_prices.py  # Перерахунок середніх цін
│   └── backup.py              # Резервні копії
└── templates/                 # HTML-шаблони (Bootstrap 5)
```

### Потік заявки

```mermaid
flowchart LR
    A([Прораб]) -->|Створює заявку| B[new]
    B --> C{Менеджер}
    C -->|Відхиляє| D[rejected]
    C -->|Погоджує| E[approved]
    E -->|Передає в закупівлю| F[purchasing]
    F -->|Логіст відправляє| G[transit]
    G -->|Прораб підтверджує прийом + QR| H[completed]
    H -->|Автоматично bulk_create| I[(Transaction IN)]
    I --> J[Залишок на складі +]
```

### Складська операція

```mermaid
flowchart LR
    A[Прихід IN] --> D[(Transaction)]
    B[Списання OUT] --> D
    C[Втрати LOSS] --> D
    D --> S[Залишок = IN − OUT − LOSS]
    A --> E[Середньозважена ціна закупівель]
    D --> F[AuditLog поле-рівень]
```

---

## Моделі даних

```
Warehouse (Склад / Об'єкт)
    ├── Transaction             рухи товару; залишок = IN − OUT − LOSS
    ├── Order                   заявки на закупівлю
    ├── ConstructionStage       етапи будівництва
    └── UserProfile.warehouses  доступ користувачів

Order (Заявка)
    ├── OrderItem               позиції (матеріал + кількість + ціна)
    │   └── material FK         PROTECT — неможливо видалити матеріал з активними позиціями
    ├── OrderComment            коментарі / чат
    ├── Transaction             створюється при прийомі товару (bulk_create)
    └── is_deleted / deleted_at м'яке видалення (кошик)

Material (Матеріал)
    ├── Category                категорія
    ├── SupplierPrice           прайс постачальників
    │   └── idx: (supplier, material)
    └── Transaction             повна історія руху

Transaction (Рух матеріалу)
    ├── type: IN | OUT | LOSS
    ├── material FK             PROTECT
    ├── warehouse FK            PROTECT
    ├── transfer_group_id       зв'язок пари переміщень
    ├── is_deleted / deleted_at м'яке видалення
    └── AuditLog                хто / коли / що змінив (старе → нове значення)
```

---

## Ролі користувачів

Ролі в інтерфейсі (детальніше в [docs/architecture.md](docs/architecture.md)):
- **Менеджер** (`is_staff`): повний доступ до всіх складів, заявок, звітів і кошика.
- **Прораб**: працює лише зі своїми складами (`UserProfile.warehouses`).
- **Логіст** (група Logistics): монітор логістики, відправка й друк заявок.
- **Фінансист** (група Finance): лише перегляд звітів і аналітики по всіх об'єктах.

| Можливість | Менеджер | Логіст | Прораб | Фінансист |
|------------|:--------:|:------:|:------:|:---------:|
| Всі склади та заявки | + | монітор відправок | свої | у звітах |
| Погодження / відхилення заявок | + | - | - | - |
| Відправка заявки (transit) | + | + | - | - |
| Кошик, ручний прихід | + | - | - | - |
| Звіти та аналітика | + | - | план/факт своїх | + (перегляд) |
| Створення заявок | + | - | + | - |
| Підтвердження прийому товару | + | - | + | - |
| Списання матеріалів | + | - | + | - |

Ініціалізація груп:
```bash
python manage.py init_rbac
```

---

## Management Commands

### `seed_data`
Генерує демо-дані: склади, матеріали, заявки, транзакції, постачальники.
```bash
python manage.py seed_data
```

### `init_rbac`
Ініціалізує групи та Django permissions для 4 ролей (Manager, Logistics, Foreman, Finance).
```bash
python manage.py init_rbac
```

### `backup`
Копія бази даних і, з `--with-media`, завантажених фото. Див. [Резервні копії](#резервні-копії).
```bash
python manage.py backup
```

### `recalculate_prices`
Перераховує середні ціни за тим, що зараз лежить на складах, і дає ціну списанням, проведеним по 0 грн. Потрібна один раз після оновлення системи, у якій уже є операції: далі ціни рахуються самі. Без `--confirm` лише показує, що зміниться. Перед записом зробіть `backup`.
```bash
python manage.py recalculate_prices
python manage.py recalculate_prices --confirm
```

### `cleanup_transactions`
Назавжди видаляє з кошика транзакції, які пролежали там довше за вказаний час. Без `--confirm` лише показує кількість.
```bash
python manage.py cleanup_transactions --days=365
python manage.py cleanup_transactions --days=365 --confirm
```
Живих транзакцій команда не чіпає: залишок рахується як сума всіх рухів, тож видаляти старі не можна.

---

## API Endpoints

| Endpoint | Метод | Опис | Auth |
|----------|-------|------|------|
| `GET /health/` | GET | Health check для load balancer | Ні |
| `/ajax/materials/` | GET | Пошук матеріалів (autocomplete) | Session |
| `/ajax/warehouse/<id>/stock/` | GET | Залишки по складу | Session |
| `/ajax/load-stages/` | GET | Етапи будівництва для select | Session |

### Приклад відповіді `/health/`

```json
{
  "status": "healthy",
  "database": "ok"
}
```

### Приклад відповіді `/ajax/warehouse/<id>/stock/`

```json
[
  {
    "material_id": 42,
    "material_name": "Цемент М400",
    "unit": "кг",
    "quantity": 1500.0,
    "avg_price": 4.75
  }
]
```

> AJAX-ендпоінти захищені rate limiting: 30–120 запитів/хв залежно від типу.

---

## Production Deployment

### Системні вимоги

- Python 3.11+
- PostgreSQL 14+
- Gunicorn (входить у `requirements.txt`)
- Nginx або інший reverse proxy
- Redis (рекомендовано для кешування при масштабуванні)

### .env для production

```dotenv
DJANGO_ENV=production
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=<згенерований-ключ>
DJANGO_ALLOWED_HOSTS=yourdomain.com
CSRF_TRUSTED_ORIGINS=https://yourdomain.com

DB_PASSWORD=<strong-password>

# Фото віддає nginx після перевірки доступу (див. location /protected-media/ нижче)
DJANGO_MEDIA_X_ACCEL_REDIRECT=True

# Застосунок стоїть за nginx. Без цього HTTPS-перенаправлення зациклиться
DJANGO_BEHIND_PROXY=True

# HTTPS та HSTS
DJANGO_SECURE_SSL_REDIRECT=True
DJANGO_SECURE_HSTS_SECONDS=31536000

# Redis кеш (потрібен пакет: pip install redis)
CACHE_BACKEND=django.core.cache.backends.redis.RedisCache
CACHE_LOCATION=redis://127.0.0.1:6379/1

# CSP (опційно, для дебагу)
# DJANGO_CSP_REPORT_ONLY=True
```

### Деплой

```bash
# Збір статики
python manage.py collectstatic --noinput

# Міграції
python manage.py migrate

# Ініціалізація ролей
python manage.py init_rbac

# Запуск Gunicorn
gunicorn construction_crm.wsgi:application \
  --bind 0.0.0.0:8000 \
  --workers 4 \
  --timeout 120 \
  --access-logfile -
```

### Мінімальна конфігурація Nginx

```nginx
server {
    listen 80;
    server_name yourdomain.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name yourdomain.com;

    # Типово nginx приймає лише 1 МБ, і фото накладної не завантажується (помилка 413).
    # Застосунок приймає фото до 10 МБ
    client_max_body_size 12m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /static/ {
        alias /path/to/project/staticfiles/;
    }

    # Завантажені фото (заявки, ТТН, транзакції) віддає nginx, але лише після
    # перевірки доступу в Django (X-Accel-Redirect). Напряму /media/ не відкривається.
    location /protected-media/ {
        internal;
        alias /path/to/project/media/;
    }
}
```

### Резервні копії

Команда `backup` складає копії в `BACKUP_DIR` (типово `backups/` у проєкті) і лишає 14 останніх. Потрібен клієнт PostgreSQL (`postgresql-client`), не старіший за сервер. У Docker-образі він уже є.

Щоб копії робилися самі, додайте їх у розклад. Приклад для `crontab -e`: база щоночі о 2:00, фото щонеділі о 3:00.

```cron
0 2 * * * cd /path/to/project && venv/bin/python manage.py backup
0 3 * * 0 cd /path/to/project && venv/bin/python manage.py backup --with-media
```

**Що є в копії:** усі дані з бази, а з `--with-media` ще й фото.
**Чого немає:** файлу `.env` з паролями й самого коду. `.env` збережіть окремо в надійному місці.

Копія на тому самому диску не врятує, якщо зламається диск. Регулярно переносьте файли на інший комп'ютер або в хмару. У копії є всі дані фірми, тож не викладайте її у відкритий доступ.

Відновлення в порожню базу:

```bash
createdb -h localhost -U postgres warehouse_restored
pg_restore -h localhost -U postgres --no-owner --dbname=warehouse_restored backups/db_2026-12-27_020000.dump
tar -xzf backups/media_2026-12-27_030000.tar.gz   # фото, папка media/
```

Далі вкажіть `DB_NAME=warehouse_restored` у `.env` і запустіть застосунок. Так стара база лишається недоторканою, доки ви не перевірите нову. Спробуйте відновлення один раз заздалегідь.

### Перевірка після деплою

```bash
curl https://yourdomain.com/health/
# {"status": "healthy", "database": "ok"}
```

---

## Тестування

```bash
# Всі тести
python manage.py test warehouse --noinput

# Конкретний модуль
python manage.py test warehouse.tests.test_services

# З виводом деталей
python manage.py test warehouse --verbosity=2
```

**Покриття тестів:** понад 340 тестів

Тести автоматично запускаються в GitHub Actions на кожен push у `main` і на кожен pull request (`.github/workflows/tests.yml`), на PostgreSQL 16.

Покриття коду тестами (зараз близько 80%) рахує `coverage`. Звіт видно в підсумку кожного запуску GitHub Actions, і CI падає, якщо покриття опуститься нижче 75%. Локально:

```bash
pip install coverage
coverage run manage.py test && coverage report
```

Стиль коду перевіряє [ruff](https://docs.astral.sh/ruff/): CI падає, якщо `ruff check` знаходить помилку або код не відформатований. Перед комітом:

```bash
pip install ruff==0.17.8
ruff check . && ruff format .
```

Комміт, який лише відформатував увесь код, записаний у `.git-blame-ignore-revs`, тож `git blame` на GitHub його пропускає.

| Область | Опис |
|---------|------|
| `InventoryService` | Прихід, списання, bulk операції, середня ціна |
| Заявки | CRUD, статуси, розділення |
| Транзакції | Переміщення, м'яке видалення, group_id |
| Soft-delete | Кошик для заявок і транзакцій, відновлення |
| Audit log | Поле-рівневий лог, diff старе → нове значення |
| QR / Excel імпорт | Сканування, парсинг xlsx, валідація |
| Сповіщення | Email, Telegram: нова заявка, статус, коментар |
| Контроль доступу | Прораб не бачить чужі склади, staff-only |
| AJAX-ендпоінти | Пошук матеріалів, залишки |
| Views / Reports | Звіти, фільтри, Excel-експорт |

---

## Безпека

| Механізм | Реалізація |
|----------|-----------|
| Автентифікація | Django session-based auth |
| Авторизація | Role-based (`is_staff`) + warehouse-level ACL + Django Groups |
| CSRF | Увімкнено, `CSRF_TRUSTED_ORIGINS` обов'язковий у production |
| XSS | Django template auto-escaping + Excel formula injection sanitization |
| SQL Injection | Тільки ORM, без raw queries |
| Content Security Policy | `CSPMiddleware` без сторонніх джерел: бібліотеки лежать у `static/vendor`; `DJANGO_CSP_REPORT_ONLY` для дебагу |
| Rate Limiting (login) | 10 спроб / 5 хв на IP, повертає HTTP 429 |
| Rate Limiting (AJAX) | 30–120 req/хв на ендпоінтах (`@rate_limit`) |
| Referential Integrity | `on_delete=PROTECT` на критичних FK (Material, Warehouse у транзакціях) |
| Завантаження файлів | Ліміт 10 МБ, whitelist розширень |
| Аудит | `AuditLog` з IP, користувачем і дифом полів на кожну зміну |
| HSTS | `DJANGO_SECURE_HSTS_SECONDS=31536000` у production |
| SSL Redirect | `DJANGO_SECURE_SSL_REDIRECT=True` у production |

---

<div align="center">

**Author:** Andrii Danylchuk &nbsp;·&nbsp; [GitHub](https://github.com/cs-kpnu/build-flow)

</div>
