from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from agent_app import views


class LlmModelAvailabilityTests(SimpleTestCase):
    def test_gone_error_counts_as_model_unavailable(self):
        exc = RuntimeError("Error code: 410 - model has been retired")
        self.assertTrue(views._is_model_unavailable(exc))

    def test_rate_limit_is_not_model_unavailable(self):
        self.assertFalse(views._is_model_unavailable(RuntimeError("429 Too Many Requests")))

    def test_http_410_falls_back_to_next_model(self):
        requested_model = "dead-model"
        fallback_model = "fallback-model"
        attempted_models = []

        def create_completion(**kwargs):
            attempted_models.append(kwargs["model"])
            if kwargs["model"] == requested_model:
                raise RuntimeError("Error code: 410 - model has been retired")
            return SimpleNamespace(model=kwargs["model"], choices=[])

        with self.settings(
            NVIDIA_MODEL_TIERS={
                "fallback": {"model_id": fallback_model, "speed": 1},
            },
            OMNIROUTE_DEFAULT_MODEL=fallback_model,
        ):
            with patch.object(
                views.client.chat.completions,
                "create",
                side_effect=create_completion,
            ):
                response = views.llm_create_resilient(
                    model=requested_model,
                    messages=[{"role": "user", "content": "Hello"}],
                )

        self.assertEqual(response.model, fallback_model)
        self.assertEqual(attempted_models, [requested_model, fallback_model])
