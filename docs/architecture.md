# Архітектура Budsklad ERP

Документ описує, як влаштований застосунок: шари коду, модель даних, життєвий цикл заявки, облік залишків і модель доступу. Описано поточний стан коду в `main`.

## 1. Загальна схема

```mermaid
flowchart LR
    U[Браузер: менеджер / прораб] -->|HTTPS| N[nginx]
    N -->|/static/| S[(staticfiles)]
    N -->|proxy| G[gunicorn + Django]
    G --> V[views]
    V --> SV[services: inventory, notifications, excel]
    SV --> DB[(PostgreSQL)]
    V --> DB
    G -->|X-Accel-Redirect| N
    N -->|/protected-media/ internal| M[(media: фото)]
    SV -.->|після коміту, у фоні| E[Email / Telegram]
```

- **construction_crm/**: налаштування Django (окремі режими `development` і `production` через `DJANGO_ENV`), кореневі URL, `/health/`.
- **warehouse/**: увесь предметний код.
  - `models.py`: моделі (див. розділ 2).
  - `views/`: обробники запитів, згруповані за розділами: `orders.py` (заявки, прийом, кошик), `manager.py` (погодження), `transactions.py` (склад, списання, переміщення), `reports.py` та `*_analytics.py` (звіти), `media.py` (захищені файли), `utils.py` (доступ, залишки, AJAX).
  - `services/`: бізнес-логіка без HTTP: `inventory.py` (усі рухи товару), `notifications.py` (email і Telegram), `excel_utils.py` (експорт), `cache_utils.py`.
  - `signals.py`: сповіщення про зміну статусу заявки, скидання кешу, журнал входів.
  - `middleware.py`: заголовок Content-Security-Policy.
  - `templates/`: HTML на Bootstrap 5, `static/`: JS і Chart.js.

Правило шарів: view перевіряє доступ і розбирає запит, а все, що змінює залишки, іде через `services/inventory.py`. Так перевірки залишків і блокування рядків (`select_for_update`) є в одному місці.

## 2. Модель даних

```mermaid
erDiagram
    Warehouse ||--o{ ConstructionStage : "етапи"
    ConstructionStage ||--o{ StageLimit : "кошторис"
    Material ||--o{ StageLimit : ""
    Warehouse ||--o{ Order : "куди"
    Order ||--o{ OrderItem : "позиції"
    Order ||--o{ OrderComment : "коментарі"
    Material ||--o{ OrderItem : ""
    Warehouse ||--o{ Transaction : "рухи"
    Material ||--o{ Transaction : ""
    Order ||--o{ Transaction : "прийом"
    ConstructionStage ||--o{ Transaction : "списання на етап"
    Supplier ||--o{ SupplierPrice : "прайс"
    Material ||--o{ SupplierPrice : ""
    Category ||--o{ Material : ""
    User ||--|| UserProfile : ""
    UserProfile }o--o{ Warehouse : "доступ"
```

- **Transaction**: єдине джерело правди про товар. Типи `IN` (прихід), `OUT` (витрата), `LOSS` (втрати). Окремої таблиці залишків немає: залишок рахується як `SUM(IN) − SUM(OUT + LOSS)` по складу й матеріалу.
- **Переміщення** між складами: пара транзакцій `OUT` на джерелі та `IN` на призначенні з одним `transfer_group_id`. Видаляються й відновлюються лише парою.
- **Order** і **Transaction** мають м'яке видалення (`is_deleted`, кошик). Менеджер `objects` бачить лише живі записи, `all_objects` бачить усі.
- **Material.current_avg_price**: середньозважена ціна закупівель. Враховуються лише приходи з ціною більше 0 і не від переміщень.
- **StageLimit**: плановий обсяг матеріалу на етап будівництва. Звіти план/факт порівнюють його зі списаннями `OUT` на цей етап.
- **AuditLog**: хто, коли, з якої IP і що змінив, зокрема старе й нове значення полів.

## 3. Життєвий цикл заявки

```mermaid
stateDiagram-v2
    [*] --> new: прораб створює
    new --> approved: менеджер погоджує
    new --> rejected: менеджер відхиляє
    approved --> rejected
    purchasing --> rejected
    transit --> rejected
    approved --> purchasing: передача в закупівлю
    purchasing --> transit: логіст відправляє
    approved --> completed: прийом на складі
    purchasing --> completed
    transit --> completed: прийом + фото ТТН
    completed --> [*]
    rejected --> [*]
```

- Статус `rfq` (запит ціни) є в моделі, і з нього теж можна погодити заявку, але жодна дія в інтерфейсі в нього не переводить (лише адмін-панель).
- Переходи перевіряються на сервері. Наприклад, відправити можна лише заявку в закупівлі, а погодити лише нову, тож прийняту заявку не можна прийняти вдруге.
- Прийом (`inventory.process_order_receipt`) спершу валідує всі позиції, потім одним `bulk_create` створює транзакції й ставить статус `completed`. Рядок заявки блокується, щоб два паралельні прийоми не задвоїли товар.
- Прораб редагує лише свої нові заявки. Після погодження зміни вносить менеджер.
- Після зміни статусу автор і відповідальний за склад отримують email і Telegram. Відправка відбувається після коміту транзакції у фоновому потоці (`transaction.on_commit`), тож запит її не чекає, а при відкаті нічого не надсилається.

## 4. Доступ

Доступ визначають дві речі:

1. **`is_staff`**: менеджер. Бачить усі склади, звіти, кошик, погоджує заявки, вносить ручний прихід. Сторінки менеджера закриті декоратором `@staff_required`.
2. **Склади користувача** (`UserProfile.warehouses`): прораб бачить і змінює лише дані своїх складів. Перевірка робиться через `get_allowed_warehouses`, `restrict_warehouses_qs`, `enforce_warehouse_access_or_404` і `check_access` у `views/utils.py`. Чужий склад чи документ повертає 404, щоб не підтверджувати, що він існує.

Групи Django (`Manager`, `Logistics`, `Foreman`, `Finance`) створює команда `init_rbac` з правами для адмінки, але views перевіряють саме `is_staff` і склади користувача, а не групи.

Інші захисні механізми:
- Усі дії, що змінюють дані, приймаються лише через POST із CSRF-токеном.
- Вхід має обмеження спроб (`views/auth.py`).
- Завантажені фото віддаються лише після входу й лише тим, хто має доступ до складу документа (`views/media.py`). У продакшені файл віддає nginx через `X-Accel-Redirect`.
- Фото перевіряються Pillow (справжнє зображення, до 10 MB).
- Excel-експорт екранує формули в клітинках.
- Content-Security-Policy задано в `middleware.py`.

## 5. Тести та CI

- Тести в `warehouse/tests/`, спільні фікстури в `base.py`.
- GitHub Actions (`.github/workflows/tests.yml`) на кожен PR і push у `main`: `manage.py check`, перевірка відсутніх міграцій, тести на PostgreSQL 16, `collectstatic` у production-режимі.
- Демо-дані для локального запуску та скріншотів: `python manage.py seed_data`.
