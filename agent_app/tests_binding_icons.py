"""Favicon/icon istekleri parmak izi ihlali sayılmamalı.

Tarayıcı bu istekleri Client-Hints başlıkları olmadan gönderir; parmak izi
değişir ve middleware yanlışlıkla tüm refresh token ailesini iptal eder.
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from agent_app.binding_middleware import RequestBindingMiddleware


class IconRequestBindingTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = RequestBindingMiddleware(lambda request: None)

    def _request(self, path):
        return self.factory.get(path, HTTP_USER_AGENT='Mozilla/5.0')

    @patch('agent_app.tokens.read_tokens', return_value=('access-token', None))
    @patch(
        'agent_app.tokens.decode_access_token',
        return_value={'fp': 'baska-istemci', 'net': '127.0.0.0', 'iat': 1},
    )
    def test_favicon_is_exempt_from_fingerprint_check(self, _decode, _read):
        self.assertIsNone(self.middleware.process_request(self._request('/favicon.ico')))

    @patch('agent_app.tokens.read_tokens', return_value=('access-token', None))
    @patch(
        'agent_app.tokens.decode_access_token',
        return_value={'fp': 'baska-istemci', 'net': '127.0.0.0', 'iat': 1},
    )
    def test_apple_touch_icon_is_exempt_from_fingerprint_check(self, _decode, _read):
        self.assertIsNone(
            self.middleware.process_request(self._request('/apple-touch-icon.png'))
        )

    @patch('agent_app.tokens.read_tokens', return_value=('access-token', None))
    @patch(
        'agent_app.tokens.decode_access_token',
        return_value={'fp': 'baska-istemci', 'net': '127.0.0.0', 'iat': 1},
    )
    def test_normal_page_still_enforces_fingerprint(self, _decode, _read):
        response = self.middleware.process_request(self._request('/chat/'))
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 401)

    def test_missing_csrf_cookie_is_restored_on_response(self):
        request = self._request('/chat/')
        request.user = SimpleNamespace(is_authenticated=True)
        response = self.middleware.process_response(request, HttpResponse('ok'))
        self.assertIn('emog_csrf', response.cookies)

    def test_csrf_cookie_lifetime_covers_refresh_token_lifetime(self):
        from django.conf import settings

        self.assertGreaterEqual(
            settings.CSRF_COOKIE_MAX_AGE,
            settings.REFRESH_TOKEN_TTL_DAYS * 24 * 3600,
        )

    @patch('agent_app.tokens.read_tokens', return_value=('stale-access-token', None))
    @patch(
        'agent_app.tokens.decode_access_token',
        return_value={'fp': 'eski-istemci', 'net': '127.0.0.0', 'iat': 1},
    )
    def test_login_page_ignores_a_stale_access_token(self, _decode, _read):
        # Oturum iptal edildikten sonra eski emog_at çerezi kalmış olabilir;
        # giriş sayfası bu yüzden bloklanmamalı.
        self.assertIsNone(self.middleware.process_request(self._request('/auth/login/')))
