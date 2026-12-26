"""
Тести сповіщень про зміну статусу заявки (email + Telegram).
"""
from unittest import mock

from django.core import mail
from django.db import transaction
from django.test import override_settings

from warehouse.services import notifications
from warehouse.tests.base import BaseTestCase


@override_settings(
    NOTIFICATIONS_ASYNC=False,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    TELEGRAM_BOT_TOKEN='test-token',
)
class OrderStatusNotificationTests(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.foreman_user.email = 'foreman@example.com'
        self.foreman_user.save()
        self.order = self.make_order(status='new')

    def _change_status(self, new_status, actor=None):
        self.order.status = new_status
        if actor is not None:
            self.order._actor = actor
        self.order.save()

    def test_email_sent_to_author_after_commit(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self._change_status('approved', actor=self.staff_user)
            # Поки транзакція не закомічена, нічого не відправлено
            self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['foreman@example.com'])
        self.assertIn(f'#{self.order.id}', mail.outbox[0].subject)

    def test_actor_is_not_notified(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self._change_status('approved', actor=self.foreman_user)
        self.assertEqual(callbacks, [])
        self.assertEqual(len(mail.outbox), 0)

    def test_no_actor_does_not_crash(self):
        messages = notifications.build_status_change_messages(
            self.order, 'new', 'approved', actor=None
        )
        self.assertEqual(len(messages), 1)
        self.assertIn('Система', messages[0][3])

    def test_same_status_sends_nothing(self):
        messages = notifications.build_status_change_messages(
            self.order, 'new', 'new', actor=self.staff_user
        )
        self.assertEqual(messages, [])

    def test_telegram_text_is_html_escaped(self):
        profile = self.foreman_user.profile
        profile.telegram_chat_id = '12345'
        profile.save()
        self.order.note = '<b>bold</b> & co'
        self.order.save()

        with mock.patch('warehouse.services.notifications.requests.post') as post:
            post.return_value.ok = True
            with self.captureOnCommitCallbacks(execute=True):
                self._change_status('approved', actor=self.staff_user)

        post.assert_called_once()
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['chat_id'], '12345')
        self.assertIn('&lt;b&gt;bold&lt;/b&gt; &amp; co', payload['text'])
        self.assertTrue(payload['text'].startswith('<b>'))

    def test_nothing_sent_when_transaction_rolls_back(self):
        class Boom(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            try:
                with transaction.atomic():
                    self._change_status('approved', actor=self.staff_user)
                    raise Boom
            except Boom:
                pass
        self.assertEqual(callbacks, [])
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(NOTIFICATIONS_ASYNC=True)
    def test_async_mode_uses_background_executor(self):
        executor = mock.Mock()
        with mock.patch.object(notifications, '_get_executor', return_value=executor):
            with self.captureOnCommitCallbacks(execute=True):
                self._change_status('approved', actor=self.staff_user)
        executor.submit.assert_called_once()
        func, messages = executor.submit.call_args.args
        self.assertIs(func, notifications._deliver)
        self.assertEqual(messages[0][0], 'email')
        # У фоновому режимі сам запит нічого не відправляє
        self.assertEqual(len(mail.outbox), 0)
