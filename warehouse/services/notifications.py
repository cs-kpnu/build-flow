"""
Сервіс нотифікацій: нова заявка, зміна статусу, коментар.
Підтримує Email та Telegram.

Відправка не блокує запит: отримувачів і тексти готуємо одразу (це швидкі
запити до БД), а самі email і Telegram відправляються після коміту транзакції
у фоновому потоці. Якщо транзакцію відкотили, нічого не відправляється.

Налаштування NOTIFICATIONS_ASYNC=False вмикає синхронну відправку
(зручно для тестів і налагодження).
"""

import html
import logging
from concurrent.futures import ThreadPoolExecutor

import requests
from django.conf import settings
from django.db import transaction
from django.core.mail import send_mail
from django.contrib.auth import get_user_model
from django.db.models import Q

from ..templatetags.warehouse_math import qty

logger = logging.getLogger("warehouse")

User = get_user_model()

# Людиночитані назви статусів
STATUS_LABELS = {
    "new": "Нова",
    "rfq": "Запит ціни (RFQ)",
    "approved": "Погоджено",
    "purchasing": "У закупівлі",
    "transit": "В дорозі",
    "completed": "Виконано / На складі",
    "rejected": "Відхилено",
}

# Емодзі для кожного статусу
STATUS_EMOJI = {
    "new": "🆕",
    "rfq": "📋",
    "approved": "✅",
    "purchasing": "🛒",
    "transit": "🚚",
    "completed": "📦",
    "rejected": "🚫",
}


def _build_message(order, old_status, new_status, actor):
    """Формує текст повідомлення."""
    old_label = STATUS_LABELS.get(old_status, old_status)
    new_label = STATUS_LABELS.get(new_status, new_status)
    emoji = STATUS_EMOJI.get(new_status, "🔔")
    actor_name = (actor.get_full_name() or actor.username) if actor else "Система"

    subject = f"{emoji} Заявка #{order.id}: {old_label} → {new_label}"

    body = (
        f"{emoji} Зміна статусу заявки #{order.id}\n\n"
        f"Склад: {order.warehouse.name}\n"
        f"Статус: {old_label} → {new_label}\n"
        f"Хто змінив: {actor_name}\n"
    )
    if order.expected_date:
        body += f"Очікувана дата: {order.expected_date.strftime('%d.%m.%Y')}\n"
    if order.note:
        body += f"Примітка: {order.note[:200]}\n"

    return subject, body


def send_email_notification(recipient_email, subject, body):
    """Надсилає email. Безпечно ковтає всі помилки."""
    if not recipient_email:
        return
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient_email],
            fail_silently=False,
        )
    except Exception as exc:
        logger.warning("Email notification failed to %s: %s", recipient_email, exc)


def send_telegram_notification(chat_id, text):
    """Надсилає повідомлення через Telegram Bot API. Безпечно ковтає помилки."""
    if not chat_id:
        return
    token = getattr(settings, "TELEGRAM_BOT_TOKEN", None)
    if not token:
        logger.debug("TELEGRAM_BOT_TOKEN not set — skipping Telegram notification.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=5,
        )
        if not resp.ok:
            logger.warning(
                "Telegram notification failed (chat_id=%s): %s", chat_id, resp.text
            )
    except Exception as exc:
        logger.warning("Telegram notification error (chat_id=%s): %s", chat_id, exc)


_executor = None


def _get_executor():
    """Один невеликий пул потоків на процес, створюється при першому виклику."""
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="notifications"
        )
    return _executor


def _deliver(messages):
    """
    Відправляє підготовлені повідомлення. Працює лише з рядками, без звернень
    до БД, тому безпечно виконується у фоновому потоці.
    """
    for kind, target, subject, text in messages:
        try:
            if kind == "email":
                send_email_notification(target, subject, text)
            elif kind == "telegram":
                send_telegram_notification(target, text)
        except Exception as exc:  # pragma: no cover - захисна сітка
            logger.warning("Notification delivery failed (%s): %s", kind, exc)


def _dispatch(messages):
    if getattr(settings, "NOTIFICATIONS_ASYNC", True):
        _get_executor().submit(_deliver, messages)
    else:
        _deliver(messages)


def build_status_change_messages(order, old_status, new_status, actor=None):
    """
    Повертає список повідомлень (kind, target, subject, text) для зміни статусу.

    Отримувачі:
    - Автор заявки (created_by)
    - Відповідальний за склад (warehouse.responsible_user) — якщо інший
    Того, хто сам змінив статус, не сповіщаємо.
    """
    if old_status == new_status:
        return []

    recipients = set()
    if order.created_by_id:
        recipients.add(order.created_by_id)
    if order.warehouse.responsible_user_id:
        recipients.add(order.warehouse.responsible_user_id)
    if actor and actor.pk:
        recipients.discard(actor.pk)

    if not recipients:
        return []

    subject, body = _build_message(order, old_status, new_status, actor)
    return _messages_for(recipients, subject, body)


def _messages_for(user_ids, subject, body):
    """Готує email і Telegram для кожного користувача, який має ці контакти."""
    # Telegram отримує HTML, тому дані користувача (примітка, назва складу) екрануємо
    tg_text = f"<b>{html.escape(subject)}</b>\n\n{html.escape(body)}"

    messages = []
    users = User.objects.filter(pk__in=user_ids, is_active=True).select_related(
        "profile"
    )
    for user in users:
        if user.email:
            messages.append(("email", user.email, subject, body))
        chat_id = getattr(getattr(user, "profile", None), "telegram_chat_id", None)
        if chat_id:
            messages.append(("telegram", chat_id, subject, tg_text))
    return messages


def notify_order_status_change(order, old_status, new_status, actor=None):
    """
    Головна функція: готує email + Telegram для всіх, хто має бути сповіщений,
    і відправляє їх після коміту поточної транзакції, не затримуючи запит.
    """
    messages = build_status_change_messages(order, old_status, new_status, actor)
    if not messages:
        return
    transaction.on_commit(lambda: _dispatch(messages))


def _manager_ids(order, exclude):
    """
    Менеджери, яким писати про заявку: відповідальний за склад, а якщо його не
    призначено, він сам автор дії або не менеджер — усі активні менеджери.
    """
    managers = User.objects.filter(is_active=True).filter(
        Q(is_staff=True) | Q(is_superuser=True)
    )
    ids = set(managers.values_list("pk", flat=True))
    if exclude and exclude.pk:
        ids.discard(exclude.pk)
    responsible = order.warehouse.responsible_user_id
    return {responsible} if responsible in ids else ids


def _user_name(user):
    return (user.get_full_name() or user.username) if user else "Система"


def _send(user_ids, subject, body):
    if not user_ids:
        return
    messages = _messages_for(user_ids, subject, body)
    if messages:
        transaction.on_commit(lambda: _dispatch(messages))


# Довгий список у сповіщенні ніхто не читає, решта — за посиланням
MAX_ITEMS_IN_MESSAGE = 10


def notify_new_order(order, url=""):
    """Повідомляє менеджера про нову заявку. Автора не сповіщаємо."""
    urgent = order.priority == "critical"
    prefix = "🔥 Термінова заявка" if urgent else "🆕 Нова заявка"
    subject = f"{prefix} #{order.pk}: {order.warehouse.name}"

    lines = [
        f"Об'єкт: {order.warehouse.name}",
        f"Автор: {_user_name(order.created_by)}",
        f"Пріоритет: {order.get_priority_display()}",
    ]
    if order.expected_date:
        lines.append(f"Потрібно до: {order.expected_date:%d.%m.%Y}")
    items = list(order.items.select_related("material").order_by("pk"))
    if items:
        lines += ["", "Матеріали:"]
        for item in items[:MAX_ITEMS_IN_MESSAGE]:
            lines.append(
                f"- {item.material.name}: {qty(item.quantity)} {item.material.unit}"
            )
        if len(items) > MAX_ITEMS_IN_MESSAGE:
            lines.append(f"- і ще {len(items) - MAX_ITEMS_IN_MESSAGE}")
    if order.note:
        lines += ["", f"Примітка: {order.note[:200]}"]
    if url:
        lines += ["", url]
    _send(_manager_ids(order, order.created_by), subject, "\n".join(lines))


def notify_order_comment(comment, manager_url="", author_url=""):
    """
    Коментар менеджера отримує автор заявки, коментар прораба — менеджер.
    """
    order, author = comment.order, comment.author
    if author.is_staff or author.is_superuser:
        recipients = {order.created_by_id} - {None, author.pk}
        creator = order.created_by
        # Заявку міг створити інший менеджер, а в нього своя сторінка заявки
        url = manager_url if creator and creator.is_staff else author_url
    else:
        recipients, url = _manager_ids(order, author), manager_url
    body = f"{_user_name(author)}:\n{comment.text[:500]}"
    if url:
        body += f"\n\n{url}"
    _send(recipients, f"💬 Заявка #{order.pk}, {order.warehouse.name}: коментар", body)
