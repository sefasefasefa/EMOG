import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from agent_app import views
from agent_app.storyboard.schema import StoryboardError, validate_storyboard


FIXTURE_DIR = (
    Path(__file__).resolve().parents[2]
    / "services"
    / "storyboard-engine"
    / "tests"
    / "fixtures"
)
if not FIXTURE_DIR.is_dir():
    # Bu checkout'ta test dosyasi depo kokunun dogrudan bir altindadir.
    FIXTURE_DIR = (
        Path(__file__).resolve().parents[1]
        / "services"
        / "storyboard-engine"
        / "tests"
        / "fixtures"
    )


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


class StoryboardSchemaTests(SimpleTestCase):
    def load_fixture(self, name):
        return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))

    def test_valid_fixture_is_accepted(self):
        data = self.load_fixture("storyboard_valid.json")
        self.assertEqual(validate_storyboard(data)["version"], 1)

    def test_unknown_field_is_rejected(self):
        data = self.load_fixture("storyboard_invalid_unknown_field.json")
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)

    def test_bad_type_is_rejected(self):
        with self.assertRaises(StoryboardError) as context:
            validate_storyboard({"version": 1, "scenes": "not-a-list"})
        self.assertEqual(context.exception.path, "scenes")

    def test_invalid_enum_is_rejected(self):
        data = self.load_fixture("storyboard_valid.json")
        data["scenes"][0]["time"] = "noontime"
        with self.assertRaises(StoryboardError) as context:
            validate_storyboard(data)
        self.assertEqual(context.exception.path, "scenes[0].time")

    def test_empty_scene_id_is_rejected(self):
        data = self.load_fixture("storyboard_valid.json")
        data["scenes"][0]["id"] = ""
        with self.assertRaises(StoryboardError) as context:
            validate_storyboard(data)
        self.assertEqual(context.exception.path, "scenes[0].id")

    def test_empty_background_palette_is_rejected(self):
        data = self.load_fixture("storyboard_valid.json")
        data["scenes"][0]["background"]["palette"] = []
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)

    def test_integer_duration_is_accepted(self):
        data = self.load_fixture("storyboard_valid.json")
        data["scenes"][0]["duration"] = 6
        self.assertEqual(validate_storyboard(data)["scenes"][0]["duration"], 6)

    def test_boolean_is_not_accepted_as_a_number(self):
        data = self.load_fixture("storyboard_valid.json")
        data["scenes"][0]["duration"] = True
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)

    def test_float_version_is_rejected(self):
        data = self.load_fixture("storyboard_valid.json")
        data["version"] = 1.0
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)

    def test_unknown_field_inside_a_scene_is_rejected(self):
        data = self.load_fixture("storyboard_valid.json")
        data["scenes"][0]["extra"] = 1
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)

    def test_valid_fixture_is_returned_unchanged(self):
        data = self.load_fixture("storyboard_valid.json")
        result = validate_storyboard(data)
        self.assertEqual(result, data)
        self.assertEqual(result["scenes"][0]["duration"], data["scenes"][0]["duration"])
