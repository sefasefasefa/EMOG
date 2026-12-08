from django.test import SimpleTestCase

from agent_app import views


class LlmModelAvailabilityTests(SimpleTestCase):
    def test_gone_error_counts_as_model_unavailable(self):
        exc = RuntimeError("Error code: 410 - model has been retired")
        self.assertTrue(views._is_model_unavailable(exc))

    def test_rate_limit_is_not_model_unavailable(self):
        self.assertFalse(views._is_model_unavailable(RuntimeError("429 Too Many Requests")))
