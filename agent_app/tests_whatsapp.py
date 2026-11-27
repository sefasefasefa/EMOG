"""WhatsApp servisi ve telefon numarası normalizasyonu testleri."""
import json
import re

import requests
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.template.loader import render_to_string
from django.db.utils import OperationalError
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import resolve

from agent_app import whatsapp_service_manager as manager
from agent_app.models import User, WhatsAppMessage, WhatsAppSession
from agent_app.whatsapp_views import (
    WhatsAppChatsView, WhatsAppMessagesView, WhatsAppNicknameView, WhatsAppPairView,
    WhatsAppSearchView, WhatsAppStatusView,
    fetch_diagnostics, fetch_history, normalize_phone_number, _is_placeholder_name,
    retry_on_db_lock,
)


class DisplayNameTests(SimpleTestCase):
    def test_saved_name_is_not_a_placeholder(self):
        self.assertFalse(_is_placeholder_name('Ayşe Yılmaz', '905551234567@s.whatsapp.net'))

    def test_pushname_is_not_a_placeholder(self):
        self.assertFalse(_is_placeholder_name('Ali', '905551234567@s.whatsapp.net'))

    def test_raw_jid_and_number_are_placeholders(self):
        identity = '905551234567@s.whatsapp.net'
        self.assertTrue(_is_placeholder_name('', identity))
        self.assertTrue(_is_placeholder_name('905551234567', identity))
        self.assertTrue(_is_placeholder_name(identity, identity))
        self.assertTrue(_is_placeholder_name('120363346672474295@lid', identity))


class PhoneNormalizationTests(SimpleTestCase):
    def test_local_number_gets_default_country_code(self):
        self.assertEqual(
            normalize_phone_number("+90", "0532 123 45 67"),
            "+905321234567",
        )

    def test_local_number_without_leading_zero(self):
        self.assertEqual(
            normalize_phone_number("+90", "532 123 45 67"),
            "+905321234567",
        )

    def test_international_number_is_not_doubled(self):
        self.assertEqual(
            normalize_phone_number("+90", "+90 532 123 45 67"),
            "+905321234567",
        )

    def test_empty_phone_is_rejected(self):
        self.assertEqual(normalize_phone_number("+90", "  "), "")

    def test_country_code_without_plus_is_accepted(self):
        self.assertEqual(
            normalize_phone_number("90", "5321234567"),
            "+905321234567",
        )


class WhatsAppConnectTemplateTests(SimpleTestCase):
    def test_country_code_input_always_renders_90(self):
        html = render_to_string(
            "agent_app/whatsapp_connect.html",
            {"user_id": "test-user", "whatsapp_status": "not_initialized"},
        )
        self.assertIn('id="wa-country-code"', html)
        self.assertIn('value="+90"', html)
        # Ülke kodu ayrı kutuda, telefon numarası ayrı kutuda olmalı.
        self.assertIn('id="wa-phone"', html)
        country_pos = html.index('id="wa-country-code"')
        phone_pos = html.index('id="wa-phone"')
        self.assertNotEqual(country_pos, phone_pos)

    def test_pairing_progress_and_countdown_elements_render(self):
        html = render_to_string(
            "agent_app/whatsapp_connect.html",
            {"user_id": "test-user", "whatsapp_status": "pairing_code"},
        )
        self.assertIn('id="wa-pair-progress"', html)
        self.assertIn('id="wa-pair-countdown"', html)
        self.assertIn('AbortController', html)

    def test_qr_refresh_button_requests_a_fresh_qr(self):
        html = render_to_string(
            "agent_app/whatsapp_connect.html",
            {"user_id": "test-user", "whatsapp_status": "qr_ready"},
        )
        self.assertIn('async function loadQR(refresh = false)', html)
        self.assertIn("?refresh=1", html)

    def test_stale_pairing_code_is_cleared_on_retry_and_expiry(self):
        html = render_to_string(
            "agent_app/whatsapp_connect.html",
            {"user_id": "test-user", "whatsapp_status": "pairing_code"},
        )
        self.assertGreaterEqual(html.count("codeEl.textContent = '--------';"), 2)

    def test_diagnostics_panel_is_rendered(self):
        html = render_to_string(
            "agent_app/whatsapp_connect.html",
            {"user_id": "test-user", "whatsapp_status": "pairing_code"},
        )
        self.assertIn('id="wa-debug-panel"', html)
        self.assertIn('id="wa-debug-list"', html)
        self.assertIn('/api/whatsapp/diagnostics/', html)


class WhatsAppHistoryTests(SimpleTestCase):
    @patch('agent_app.whatsapp_views.requests.post')
    def test_fetch_history_posts_to_node_service(self, mock_post):
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {'success': True, 'requestId': 'r1'}
        result = fetch_history('user-1', '905321234567@s.whatsapp.net', {
            'count': 50,
            'oldestMsgId': 'ABC',
            'oldestMsgTimestamp': 1700000000000,
            'oldestMsgFromMe': False,
        })
        self.assertTrue(result['success'])
        self.assertEqual(result['requestId'], 'r1')
        self.assertIn('/api/history/user-1/', mock_post.call_args.args[0])

    @patch('agent_app.whatsapp_views.requests.post')
    def test_fetch_history_fails_soft(self, mock_post):
        mock_post.side_effect = requests.RequestException('down')
        self.assertEqual(fetch_history('user-1', 'a@b.net', {}), {'success': False})

    def test_history_url_resolves(self):
        match = resolve('/api/whatsapp/history/')
        self.assertEqual(match.url_name, 'whatsapp_history')

    @patch('agent_app.whatsapp_views.get_current_user')
    @patch('agent_app.whatsapp_views.fetch_history')
    def test_history_endpoint_still_returns_200(self, mock_fetch, mock_user):
        mock_user.return_value = SimpleNamespace(id='user-1')
        mock_fetch.return_value = {'success': True, 'requestId': 'r2'}
        from agent_app.whatsapp_views import WhatsAppHistoryView
        request = RequestFactory().post(
            '/api/whatsapp/history/',
            data=json.dumps({
                'chat_id': '905321234567@s.whatsapp.net',
                'count': 100,
                'oldest_msg_id': 'ABC',
                'oldest_msg_timestamp': 1700000000000,
            }),
            content_type='application/json',
        )
        response = WhatsAppHistoryView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(json.loads(response.content)['success'])
        self.assertEqual(mock_fetch.call_args.args[0], 'user-1')


class WhatsAppDiagnosticsTests(SimpleTestCase):
    @patch('agent_app.whatsapp_views.requests.get')
    def test_fetch_diagnostics_returns_node_events(self, mock_get):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            'events': [{
                'at': '2026-11-26T08:00:00.000Z',
                'step': 'connection_close',
                'level': 'error',
                'detail': {'code': 401, 'name': 'loggedOut'},
            }]
        }
        events = fetch_diagnostics('user-1')
        self.assertEqual(events[0]['step'], 'connection_close')
        self.assertEqual(events[0]['detail']['code'], 401)

    @patch('agent_app.whatsapp_views.requests.get')
    def test_fetch_diagnostics_fails_soft(self, mock_get):
        mock_get.side_effect = requests.RequestException('down')
        self.assertEqual(fetch_diagnostics('user-1'), [])


class WhatsAppSearchTests(SimpleTestCase):
    def test_search_url_resolves(self):
        from django.urls import resolve
        self.assertEqual(resolve('/api/whatsapp/search/').func.view_class, WhatsAppSearchView)

    def test_chat_template_has_search_results_panel(self):
        html = render_to_string(
            'agent_app/whatsapp.html',
            {
                'user_id': 'test-user',
                'whatsapp_connected': True,
                'whatsapp_status': 'connected',
                'whatsapp_phone': '',
                'whatsapp_name': '',
                'remote_enabled': False,
            },
        )
        self.assertIn('id="whatsapp-search-results"', html)
        self.assertIn("placeholder=\"Sohbet veya mesaj ara...\"", html)
        self.assertIn('wa-search-divider', html)

    def test_nickname_url_resolves(self):
        from django.urls import resolve
        match = resolve('/api/whatsapp/nickname/123@lid/')
        self.assertEqual(match.func.view_class, WhatsAppNicknameView)
        self.assertEqual(match.kwargs['chat_id'], '123@lid')

    def test_frontend_can_rename_unnamed_chats(self):
        template_path = Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'whatsapp.html'
        js_path = Path(__file__).resolve().parent / 'static' / 'js' / 'whatsapp.js'
        self.assertIn('/api/whatsapp/nickname/', template_path.read_text(encoding='utf-8'))
        self.assertIn('wa-rename-btn', js_path.read_text(encoding='utf-8'))

    def test_frontend_can_focus_a_message(self):
        js_path = Path(__file__).resolve().parent / 'static' / 'js' / 'whatsapp.js'
        js = js_path.read_text(encoding='utf-8')
        self.assertIn('focusMessage(messageId)', js)
        self.assertIn('/api/whatsapp/search/',
                      (Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'whatsapp.html').read_text(encoding='utf-8'))


class WhatsAppEditRedirectTests(SimpleTestCase):
    def test_edit_button_opens_whatsapp_panel(self):
        html = (Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'chat.html').read_text(encoding='utf-8')
        self.assertIn('<a id="whatsapp-edit" href="/whatsapp/"', html)
        self.assertNotIn('waEditBtn?.addEventListener(\'click\'', html)


class WhatsAppTestMessageTests(SimpleTestCase):
    def test_test_message_has_self_chat_fallback(self):
        html = (Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'chat.html').read_text(encoding='utf-8')
        self.assertIn('/api/whatsapp/send/', html)
        self.assertIn('EMOG • WhatsApp test mesajı', html)
        self.assertIn('sendSelfTestMessage', html)


class WhatsAppIntegrationButtonTests(SimpleTestCase):
    def test_connected_shows_wp_goto_button(self):
        html = (Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'chat.html').read_text(encoding='utf-8')
        self.assertIn("WP'ye gir", html)
        self.assertIn("if (conn.connected)", html)
        self.assertIn("whatsapp-open", html)


class WhatsAppDbLockRetryTests(SimpleTestCase):
    def test_db_writing_views_use_retry(self):
        self.assertTrue(hasattr(WhatsAppChatsView.get, '__wrapped__'))
        self.assertTrue(hasattr(WhatsAppMessagesView.get, '__wrapped__'))

    def test_retries_database_lock_then_succeeds(self):
        calls = []

        @retry_on_db_lock
        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise OperationalError('database is locked')
            return 'ok'

        self.assertEqual(flaky(), 'ok')
        self.assertEqual(len(calls), 3)

    def test_other_operational_errors_are_not_retried(self):
        calls = []

        @retry_on_db_lock
        def broken():
            calls.append(1)
            raise OperationalError('no such table')

        with self.assertRaises(OperationalError):
            broken()
        self.assertEqual(len(calls), 1)


class WhatsAppChatSyncTests(SimpleTestCase):
    def test_null_last_message_does_not_crash_sync(self):
        with patch('agent_app.whatsapp_views.WhatsAppChat.objects.update_or_create') as mocked:
            mocked.return_value = (SimpleNamespace(), True)
            WhatsAppChatsView()._sync_chats(
                SimpleNamespace(),
                [{
                    'id': '123@g.us',
                    'name': 'Test Grubu',
                    'isGroup': True,
                    'unreadCount': 0,
                    'lastMessage': None,
                }],
            )
        self.assertTrue(mocked.called)
        self.assertIsNone(mocked.call_args.kwargs['defaults']['last_message_at'])


class WhatsAppMobileLayoutTests(SimpleTestCase):
    def test_connect_screen_waits_until_connected_then_redirects(self):
        html = render_to_string(
            "agent_app/whatsapp_connect.html",
            {"user_id": "test-user", "whatsapp_status": "pairing_code"},
        )
        self.assertIn("window.location.replace('/whatsapp/')", html)

    def test_chat_template_has_mobile_topbar_and_back_button(self):
        html = render_to_string(
            "agent_app/whatsapp.html",
            {
                "user_id": "test-user",
                "whatsapp_connected": True,
                "whatsapp_status": "connected",
                "whatsapp_phone": "",
                "whatsapp_name": "",
                "remote_enabled": False,
            },
        )
        for element_id in (
            "wa-mobile-topbar",
            "wa-settings-btn",
            "wa-settings-menu",
            "wa-back-btn",
            "wa-chat-list-view",
            "wa-conversation-view",
        ):
            self.assertIn(f'id="{element_id}"', html)

    def test_whatsapp_page_hides_site_header_and_footer(self):
        html = render_to_string(
            "agent_app/whatsapp.html",
            {
                "user_id": "test-user",
                "whatsapp_connected": True,
                "whatsapp_status": "connected",
                "whatsapp_phone": "",
                "whatsapp_name": "",
                "remote_enabled": False,
            },
        )
        self.assertIn("whatsapp-fullscreen", html)
        self.assertIn("html.whatsapp-fullscreen body .header", html)
        self.assertIn("html.whatsapp-fullscreen body .footer", html)
        self.assertIn("100dvh", html)

    def test_empty_chat_preview_explains_missing_history(self):
        js_path = Path(__file__).resolve().parent / "static" / "js" / "whatsapp.js"
        js = js_path.read_text(encoding="utf-8")
        self.assertNotIn("'Mesaj yok'", js)
        self.assertIn("Geçmiş yüklenmedi", js)

    def test_chat_header_buttons_have_handlers(self):
        template_path = Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'whatsapp.html'
        html = template_path.read_text(encoding='utf-8')
        self.assertIn("btnInfo.addEventListener('click'", html)
        self.assertIn("btnMore.addEventListener('click'", html)

    def test_selected_chat_marker_survives_list_refresh(self):
        js_path = Path(__file__).resolve().parent / "static" / "js" / "whatsapp.js"
        css_path = Path(__file__).resolve().parent / "static" / "css" / "whatsapp.css"
        js = js_path.read_text(encoding="utf-8")
        css = css_path.read_text(encoding="utf-8")
        self.assertIn("chat.id === this.currentChatId", js)
        active_rule = re.search(r"\.chat-item\.active\s*\{([^}]*)\}", css)
        self.assertIsNotNone(active_rule)
        self.assertIn("border-left-color: var(--wa-accent)", active_rule.group(1))

    def test_message_input_stays_pinned_at_bottom(self):
        css_path = Path(__file__).resolve().parent / "static" / "css" / "whatsapp.css"
        css = css_path.read_text(encoding="utf-8")
        messages_rule = re.search(r"\.chat-messages\s*\{([^}]*)\}", css)
        input_rule = re.search(r"\.chat-input-area\s*\{([^}]*)\}", css)
        main_rule = re.search(r"\.whatsapp-main\s*\{([^}]*)\}", css)
        self.assertIsNotNone(messages_rule)
        self.assertIsNotNone(input_rule)
        self.assertIsNotNone(main_rule)
        self.assertIn("min-height: 0", messages_rule.group(1))
        self.assertIn("flex-shrink: 0", input_rule.group(1))
        self.assertIn("min-height: 0", main_rule.group(1))

    def test_desktop_chat_list_can_scroll(self):
        css_path = Path(__file__).resolve().parent / "static" / "css" / "whatsapp.css"
        css = css_path.read_text(encoding="utf-8")
        chats_rule = re.search(r"\.sidebar-chats\s*\{([^}]*)\}", css)
        self.assertIsNotNone(chats_rule)
        self.assertIn("overflow-y: auto", chats_rule.group(1))
        self.assertIn("min-height: 0", chats_rule.group(1))
        wrapper_rule = re.search(r"\.wa-chat-list-view\s*\{([^}]*)\}", css)
        self.assertIsNotNone(wrapper_rule)
        self.assertIn("display: flex", wrapper_rule.group(1))
        self.assertIn("min-height: 0", wrapper_rule.group(1))

    def test_css_defines_mobile_chat_view_switch(self):
        css_path = Path(__file__).resolve().parent / "static" / "css" / "whatsapp.css"
        css = css_path.read_text(encoding="utf-8")
        self.assertIn(".mobile-chat-open", css)
        self.assertIn("@media (max-width: 768px)", css)


class WhatsAppServiceManagerTests(SimpleTestCase):
    def setUp(self):
        manager._last_start_attempt = 0.0

    @override_settings(WHATSAPP_SERVICE_URL="http://localhost:3002")
    def test_healthy_service_is_not_spawned(self):
        with patch.object(manager, "_service_is_healthy", return_value=True), \
                patch.object(manager, "_spawn_service") as spawn:
            self.assertTrue(manager.ensure_service_running())
            spawn.assert_not_called()

    @override_settings(WHATSAPP_SERVICE_URL="http://localhost:3002")
    def test_unhealthy_local_service_is_spawned(self):
        with patch.object(
            manager, "_service_is_healthy", side_effect=[False, False, True]
        ), patch.object(manager, "_spawn_service") as spawn, \
                patch.object(manager.time, "sleep", return_value=None):
            self.assertTrue(manager.ensure_service_running(wait_seconds=1))
            spawn.assert_called_once()

    @override_settings(WHATSAPP_SERVICE_URL="http://example.com:3002")
    def test_remote_service_is_never_spawned(self):
        with patch.object(manager, "_service_is_healthy", return_value=False), \
                patch.object(manager, "_spawn_service") as spawn:
            self.assertFalse(manager.ensure_service_running(wait_seconds=0))
            spawn.assert_not_called()


class WhatsAppPairUrlTests(SimpleTestCase):
    """whatsapp_connect.html, /api/whatsapp/pair/ adresine POST atıyor.

    Bu route kayıtlı değilse kullanıcı HTTP 404 HTML hata sayfası görüyor.
    """

    def test_api_pair_url_resolves_to_pair_view(self):
        match = resolve('/api/whatsapp/pair/')
        self.assertIs(match.func.view_class, WhatsAppPairView)


class WhatsAppStatusPayloadTests(SimpleTestCase):
    """Kopuk bağlantıda eski hesap adı gösterilmemeli, net uyarı verilmeli."""

    @staticmethod
    def _session(status='auth_failed', connected=False):
        return SimpleNamespace(
            status=status,
            is_connected=connected,
            phone_number='905425549734' if connected else '',
            pushname='Sefa' if connected else '',
            session_data={'auth_error': 'Connection Closed'},
            last_qr_code='',
        )

    def test_lost_connection_hides_old_identity_and_explains(self):
        payload = WhatsAppStatusView._build_payload(
            self._session(), {'connected': False, 'status': 'auth_failed'}
        )
        self.assertFalse(payload['connected'])
        self.assertEqual(payload['name'], '')
        self.assertEqual(payload['phone'], '')
        self.assertIn('bağlantısı koptu', payload['message'])

    def test_connected_session_returns_identity(self):
        payload = WhatsAppStatusView._build_payload(
            self._session(status='connected', connected=True),
            {'connected': True, 'status': 'connected', 'info': {'pushname': 'Sefa'}},
        )
        self.assertTrue(payload['connected'])
        self.assertEqual(payload['name'], 'Sefa')
        self.assertEqual(payload['message'], '')

    def test_chat_ui_has_no_manual_history_button(self):
        html = render_to_string(
            "agent_app/whatsapp.html",
            {
                "user_id": "test-user",
                "whatsapp_connected": True,
                "whatsapp_status": "connected",
                "whatsapp_phone": "",
                "whatsapp_name": "",
                "remote_enabled": False,
            },
        )
        self.assertNotIn('id="btn-load-history"', html)
        self.assertNotIn('/api/whatsapp/history/', html)
        # Endpoint uyumluluk için korunur; arayüz artık otomatik backfill kullanır.
        self.assertEqual(resolve('/api/whatsapp/history/').url_name, 'whatsapp_history')

    def test_history_stats_reach_the_ui(self):
        stats = {'batches': 3, 'messages': 420, 'latest': True}
        payload = WhatsAppStatusView._build_payload(
            self._session(status='connected', connected=True),
            {'connected': True, 'status': 'connected', 'historyStats': stats},
        )
        self.assertEqual(payload['historyStats'], stats)

    def test_stale_code_is_hidden_when_service_is_unreachable(self):
        payload = WhatsAppStatusView._build_payload(
            self._session(status='pairing_failed'),
            service_available=False,
        )
        self.assertIsNone(payload['pairingCode'])

    def test_pairing_retry_fields_reach_the_ui(self):
        payload = WhatsAppStatusView._build_payload(
            self._session(status='pairing_retry'),
            {
                'connected': False, 'status': 'pairing_retry',
                'retryAttempt': 2, 'nextRetryAt': 12345, 'deadlineAt': 67890,
                'pairingError': '428', 'pairingCode': None,
            },
        )
        self.assertEqual(payload['retryAttempt'], 2)
        self.assertEqual(payload['nextRetryAt'], 12345)
        self.assertEqual(payload['deadlineAt'], 67890)
        self.assertEqual(payload['pairingError'], '428')


@patch('agent_app.whatsapp_views.WHATSAPP_SERVICE_TOKEN', 'test-token')
class WhatsAppPairingWebhookTests(TestCase):
    """Node servisinin pairing retry/failed olayları Django oturumuna işlenmeli."""

    def setUp(self):
        self.user = User.objects.create(email='pairing@example.com', username='pairing-user')
        self.headers = {'HTTP_AUTHORIZATION': 'Bearer test-token'}

    def _webhook(self, event, data):
        return self.client.post(
            '/api/whatsapp/webhook/',
            data=json.dumps({
                'user_id': str(self.user.id), 'event': event, 'data': data,
            }),
            content_type='application/json',
            **self.headers,
        )

    def test_pairing_retry_webhook_stores_attempt(self):
        response = self._webhook('pairing_retry', {
            'attempt': 1, 'nextRetryAt': 12345, 'reasonCode': 428,
        })
        self.assertEqual(response.status_code, 200)
        session = WhatsAppSession.objects.get(user=self.user)
        self.assertEqual(session.status, 'pairing_retry')
        self.assertEqual(session.session_data['retry_attempt'], 1)
        self.assertEqual(session.session_data['next_retry_at'], 12345)

    def test_pairing_failed_webhook_stores_reason(self):
        response = self._webhook('pairing_failed', {
            'attempt': 3, 'reason': 'Pairing zaman aşımı', 'reasonCode': 408,
        })
        self.assertEqual(response.status_code, 200)
        session = WhatsAppSession.objects.get(user=self.user)
        self.assertEqual(session.status, 'pairing_failed')
        self.assertEqual(session.session_data['pairing_error'], 'Pairing zaman aşımı')
        self.assertEqual(session.session_data['reason_code'], 408)

    def test_history_messages_webhook_stores_full_history(self):
        message = {
            'id': 'HISTORY1',
            'chat': {'id': '120363@g.us', 'name': ' Grup ', 'isGroup': True},
            'from': '905551234567@s.whatsapp.net',
            'fromMe': False,
            'body': 'eski mesaj',
            'type': 'text',
            'timestamp': 1795764608000,
        }
        response = self._webhook('history_messages', {'messages': [message, message]})
        self.assertEqual(response.status_code, 200)
        session = WhatsAppSession.objects.get(user=self.user)
        saved = WhatsAppMessage.objects.filter(session=session, whatsapp_id='HISTORY1')
        self.assertEqual(saved.count(), 1)
        self.assertEqual(saved.first().chat_id, '120363@g.us')
        self.assertEqual(saved.first().body, 'eski mesaj')

    def test_service_config_returns_auto_reconnect_with_valid_token(self):
        session = WhatsAppSession.objects.create(user=self.user, auto_reconnect=False)
        response = self.client.get(
            f'/api/whatsapp/service-config/{self.user.id}/', **self.headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['auto_reconnect'])

    def test_service_config_rejects_invalid_token(self):
        response = self.client.get(
            f'/api/whatsapp/service-config/{self.user.id}/',
            HTTP_AUTHORIZATION='Bearer wrong-token',
        )
        self.assertEqual(response.status_code, 401)

    def test_service_config_fails_closed_when_no_token_is_configured(self):
        with patch('agent_app.whatsapp_views.WHATSAPP_SERVICE_TOKEN', ''):
            response = self.client.get(
                f'/api/whatsapp/service-config/{self.user.id}/', **self.headers
            )
        self.assertEqual(response.status_code, 401)

    def test_logged_out_clears_stale_pairing_code(self):
        self._webhook('pairing_code', {'code': '12345678', 'phone': '+905321234567'})
        self._webhook('logged_out', {})
        session = WhatsAppSession.objects.get(user=self.user)
        self.assertNotIn('pairing_code', session.session_data)

    def test_successful_code_clears_stale_pairing_error_state(self):
        self._webhook('pairing_failed', {'attempt': 3, 'reason': 'Pairing zaman aşımı'})
        self._webhook('pairing_code', {'code': '12345678', 'phone': '+905321234567'})
        session = WhatsAppSession.objects.get(user=self.user)
        self.assertNotIn('pairing_error', session.session_data)
        self.assertNotIn('retry_attempt', session.session_data)
        self.assertEqual(session.session_data['pairing_code'], '12345678')
        payload = WhatsAppStatusView._build_payload(session)
        self.assertIsNone(payload['pairingError'])

    def test_connected_clears_pairing_state(self):
        self._webhook('pairing_failed', {'attempt': 3, 'reason': 'Pairing zaman aşımı'})
        self._webhook('connected', {'info': {'phone': '905321234567', 'pushname': 'Sefa'}})
        session = WhatsAppSession.objects.get(user=self.user)
        self.assertEqual(session.status, 'connected')
        self.assertNotIn('pairing_error', session.session_data)
        payload = WhatsAppStatusView._build_payload(session)
        self.assertIsNone(payload['pairingError'])
        self.assertIsNone(payload['retryAttempt'])


class WhatsAppStaticAssetTests(SimpleTestCase):
    """whatsapp.html, /static/css ve /static/js altındaki dosyaları yüklüyor.

    WSGI (waitress) altında runserver'ın otomatik static servisi çalışmadığı
    için bu istekler HTML 404 dönüyordu; tarayıcı da MIME uyuşmazlığı
    nedeniyle CSS/JS'yi reddediyordu.
    """

    def test_whatsapp_css_is_served_with_css_mime(self):
        response = self.client.get('/static/css/whatsapp.css')
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/css', response['Content-Type'])

    def test_whatsapp_js_is_served_with_js_mime(self):
        response = self.client.get('/static/js/whatsapp.js')
        self.assertEqual(response.status_code, 200)
        self.assertIn('javascript', response['Content-Type'])
