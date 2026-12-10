"""Studio motor durum endpoint'i (/api/studio/engine-status/) testleri."""
from unittest.mock import patch

from django.test import Client, TestCase

from agent_app import tokens
from agent_app.models import User
from agent_app.storyboard.client import EngineMisconfigured, EngineUnavailable


class EngineStatusApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(
            email="engine-status@example.com", username="engine-status"
        )
        self.client = Client()
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.url = "/api/studio/engine-status/"

    def _auth(self):
        self.client.cookies["emog_at"] = tokens.create_access_token(self.user)

    def test_requires_auth(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(resp.json().get("ok", False))

    def test_engine_up_reports_up_with_url(self):
        self._auth()
        with patch("agent_app.scene_views.EngineClient") as MockClient:
            instance = MockClient.return_value
            instance.base_url = "http://127.0.0.1:8791"
            instance.health.return_value = {"status": "ok", "engines": {"tts": "piper"}}
            resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["engine"], "up")
        self.assertEqual(payload["url"], "http://127.0.0.1:8791")
        # kisa probe timeout'u pim'lenir (sayfa yuklenince motoru bekletmez)
        instance.health.assert_called_once_with(timeout=2.0)

    def test_engine_unreachable_reports_down_not_error(self):
        self._auth()
        with patch("agent_app.scene_views.EngineClient") as MockClient:
            instance = MockClient.return_value
            instance.base_url = "http://127.0.0.1:8791"
            instance.health.side_effect = EngineUnavailable("baglanti reddedildi")
            resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["engine"], "down")
        self.assertIn("baglanti reddedildi", payload["detail"])

    def test_engine_misconfigured_reports_down(self):
        self._auth()
        with patch("agent_app.scene_views.EngineClient") as MockClient:
            instance = MockClient.return_value
            instance.base_url = "http://127.0.0.1:8791"
            instance.health.side_effect = EngineMisconfigured("HTTP 401")
            resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["engine"], "down")
