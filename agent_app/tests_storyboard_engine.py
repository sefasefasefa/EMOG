import copy
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings

from agent_app import tokens, views
from agent_app import video_generation as vg
from agent_app.models import User, VideoJob
from agent_app.storyboard.client import EngineClient, EngineError, EngineUnavailable
from agent_app.storyboard.provider import StoryboardProvider
from agent_app.storyboard.schema import StoryboardError, validate_storyboard
from agent_app.video_generation import VideoProviderNotConfigured


# agent_app/tests_storyboard_engine.py -> parents[0]=agent_app, parents[1]=depo koku
REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO_ROOT / "services" / "storyboard-engine" / "tests" / "fixtures"
RUST_SCHEMA_PATH = REPO_ROOT / "services" / "storyboard-engine" / "src" / "schema.rs"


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
        snapshot = copy.deepcopy(data)
        result = validate_storyboard(data)
        self.assertEqual(result, snapshot)
        self.assertEqual(data, snapshot)
        self.assertIs(result, data)


class PlannerTests(SimpleTestCase):
    def load_fixture(self):
        return json.loads(
            (FIXTURE_DIR / "storyboard_valid.json").read_text(encoding="utf-8")
        )

    def llm_response(self, content):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    def provider_job(self, meta):
        return SimpleNamespace(
            id="job-1",
            prompt="Bakkalın sabahı",
            duration=10,
            fps=24,
            width=1920,
            height=1080,
            meta=meta,
        )

    def engine_client_double(self, storyboard):
        client = SimpleNamespace()
        client.health = lambda: {"ok": True, "ffmpeg": True}
        client.render = lambda *args, **kwargs: "engine-job-1"
        client.status = lambda job_id: {
            "status": "completed",
            "manifest": {
                "fps": 24,
                "frames": 240,
                "duration": 10.0,
                "audio": {"engine": "none", "enabled": False},
                "storyboard": storyboard,
            },
        }
        client.fetch_video = lambda job_id, dest: dest
        return client

    def test_background_palettes_match_rust_schema(self):
        from agent_app.storyboard.planner import _BACKGROUND_PALETTES

        schema_source = RUST_SCHEMA_PATH.read_text(encoding="utf-8")
        match = re.search(
            r"pub const BACKGROUND_KINDS:\s*\[&str;\s*\d+\]\s*=\s*\[(.*?)\];",
            schema_source,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        schema_kinds = re.findall(r'"([^"]+)"', match.group(1))

        self.assertEqual(sorted(_BACKGROUND_PALETTES), sorted(schema_kinds))
        for kind in schema_kinds:
            palette = _BACKGROUND_PALETTES[kind]
            self.assertTrue(palette)
            for color in palette:
                self.assertRegex(color, r"^#[0-9a-fA-F]{6}$")

    def test_schema_enums_match_rust_schema(self):
        from agent_app.storyboard import schema as python_schema

        schema_source = RUST_SCHEMA_PATH.read_text(encoding="utf-8")
        enum_names = (
            "SILHOUETTES",
            "SCENE_TIMES",
            "SCENE_SHOTS",
            "BACKGROUND_KINDS",
            "CAMERA_MOVES",
            "BEAT_KINDS",
        )
        for name in enum_names:
            with self.subTest(enum=name):
                match = re.search(
                    rf"pub const {name}:\s*\[&str;\s*\d+\]\s*=\s*\[(.*?)\];",
                    schema_source,
                    re.DOTALL,
                )
                self.assertIsNotNone(match)
                rust_values = tuple(re.findall(r'"([^"]+)"', match.group(1)))
                self.assertEqual(getattr(python_schema, name), rust_values)

    def test_schema_fields_match_rust_structs(self):
        from agent_app.storyboard import schema as python_schema

        schema_source = RUST_SCHEMA_PATH.read_text(encoding="utf-8")
        field_contracts = (
            ("ROOT_FIELDS", "Storyboard"),
            ("CHARACTER_FIELDS", "Character"),
            ("SCENE_FIELDS", "Scene"),
            ("BACKGROUND_FIELDS", "Background"),
            ("CAMERA_FIELDS", "Camera"),
            ("BEAT_FIELDS", "Beat"),
            ("AUDIO_FIELDS", "AudioSpec"),
        )
        for python_name, rust_name in field_contracts:
            with self.subTest(struct=rust_name):
                struct_match = re.search(
                    rf"pub struct {rust_name}\s*\{{(.*?)\n\}}",
                    schema_source,
                    re.DOTALL,
                )
                self.assertIsNotNone(struct_match)
                rust_fields = []
                field_pattern = re.compile(
                    r'(?:#\[serde\((?P<attributes>[^]]*)\)\]\s*)?'
                    r'pub\s+(?P<name>\w+)\s*:\s*(?P<value_type>[^,\n]+),'
                )
                for field in field_pattern.finditer(struct_match.group(1)):
                    rename = re.search(
                        r'rename\s*=\s*"([^"]+)"',
                        field.group("attributes") or "",
                    )
                    rust_fields.append(
                        (
                            rename.group(1) if rename else field.group("name"),
                            field.group("value_type").strip(),
                        )
                    )

                python_fields = getattr(python_schema, python_name)
                self.assertEqual(
                    python_fields, tuple(name for name, _ in rust_fields)
                )
                required_name = python_name.replace(
                    "_FIELDS", "_REQUIRED_FIELDS"
                )
                python_required = getattr(
                    python_schema, required_name, python_fields
                )
                rust_required = tuple(
                    name
                    for name, value_type in rust_fields
                    if not value_type.startswith("Option<")
                )
                self.assertEqual(python_required, rust_required)

    def test_system_prompt_mentions_all_schema_fields_and_values(self):
        from agent_app.storyboard import schema as python_schema
        from agent_app.storyboard.prompts import SYSTEM_PROMPT

        constant_names = (
            "SILHOUETTES",
            "SCENE_TIMES",
            "SCENE_SHOTS",
            "BACKGROUND_KINDS",
            "CAMERA_MOVES",
            "BEAT_KINDS",
            "ROOT_FIELDS",
            "CHARACTER_FIELDS",
            "SCENE_FIELDS",
            "BACKGROUND_FIELDS",
            "CAMERA_FIELDS",
            "BEAT_FIELDS",
            "AUDIO_FIELDS",
        )
        for constant_name in constant_names:
            for value in getattr(python_schema, constant_name):
                with self.subTest(constant=constant_name, value=value):
                    self.assertRegex(
                        SYSTEM_PROMPT,
                        rf"(?<!\w){re.escape(value)}(?!\w)",
                    )

    def test_user_script_malformed_json_bypasses_llm(self):
        from agent_app.storyboard.planner import plan_storyboard

        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ) as llm:
            storyboard, meta = plan_storyboard(
                prompt="x", duration=10, user_script="{not valid json}"
            )

        llm.assert_not_called()
        self.assertEqual(meta["source"], "user_script")
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_user_script_invalid_json_schema_bypasses_llm(self):
        from agent_app.storyboard.planner import plan_storyboard

        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ) as llm:
            storyboard, meta = plan_storyboard(
                prompt="x", duration=10, user_script=json.dumps({"foo": 1})
            )

        llm.assert_not_called()
        self.assertEqual(meta["source"], "llm_fallback")
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_system_prompt_defines_duration_tolerance(self):
        from agent_app.storyboard.prompts import SYSTEM_PROMPT

        self.assertIn("en az %50'si", SYSTEM_PROMPT)
        self.assertIn("iki katı", SYSTEM_PROMPT)

    def test_duration_shortfall_is_reported(self):
        from agent_app.storyboard.planner import plan_storyboard

        with self.settings(NVIDIA_TASK_MODELS={}):
            storyboard, meta = plan_storyboard(prompt="Ali yürür.", duration=60)

        self.assertEqual(meta["requested_duration"], 60.0)
        self.assertEqual(meta["actual_duration"], 30.0)
        self.assertLess(meta["actual_duration"], meta["requested_duration"])
        self.assertIs(meta["duration_shortfall"], True)
        self.assertEqual(
            meta["actual_duration"],
            sum(scene["duration"] for scene in storyboard["scenes"]),
        )
        self.assertIn("60", meta["notes"])
        self.assertIn("30", meta["notes"])
        self.assertIn("daha kısa", meta["notes"])

    def test_camera_moves_vary_by_shot_instead_of_always_static(self):
        from agent_app.storyboard.planner import plan_storyboard

        with self.settings(NVIDIA_TASK_MODELS={}):
            storyboard, meta = plan_storyboard(
                prompt="Ali bahçede yürüyor, sonra Ayşe yanına geliyor ve konuşuyorlar. "
                "Ardından yağmur yağıyor, ikisi içeri kaçıyor ve mum yakarak oturuyorlar.",
                duration=90,
            )

        moves = [scene["camera"]["move"] for scene in storyboard["scenes"]]
        self.assertTrue(moves, "plan en az bir sahne üretmeli")
        self.assertTrue(
            any(m != "static" for m in moves),
            f"hiçbir sahne hareketli kamera üretmemiş: {moves}",
        )
        if len(moves) > 1:
            self.assertGreater(
                len(set(moves)), 1, f"tüm sahneler aynı kamera: {moves}"
            )
        for scene in storyboard["scenes"]:
            self.assertIn(
                scene["camera"]["move"],
                ("static", "pan_left", "pan_right", "zoom_in", "zoom_out"),
            )
            self.assertGreater(scene["camera"]["intensity"], 0.0)
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_user_script_dialogue_speakers_become_characters(self):
        from agent_app.storyboard.planner import plan_storyboard

        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ):
            storyboard, meta = plan_storyboard(
                prompt="x",
                duration=20,
                user_script=(
                    "Ali: Merhaba Ayşe.\n"
                    "Ayşe: Selam Ali, hava güzel.\n"
                    "Ali bahçede yürüyor."
                ),
            )

        names = [c["name"] for c in storyboard["characters"]]
        self.assertIn("Ali", names)
        self.assertIn("Ayşe", names)
        for character in storyboard["characters"]:
            self.assertIn(character["silhouette"], ("adult", "child", "elder"))
            self.assertRegex(character["palette"], r"^#[0-9a-fA-F]{6}$")
        speakers = {
            beat.get("speaker")
            for scene in storyboard["scenes"]
            for beat in scene["beats"]
            if beat.get("speaker")
        }
        self.assertTrue(speakers <= set(names), f"konuşmacılar karakter değil: {speakers - set(names)}")
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_blank_user_script_falls_through_to_llm(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        for blank in ("", "   ", "\n \n"):
            with self.subTest(blank=repr(blank)):
                with patch(
                    "agent_app.storyboard.planner._llm_create_resilient",
                    return_value=self.llm_response(json.dumps(data)),
                ) as llm:
                    storyboard, meta = plan_storyboard(
                        prompt="Bakkalın hikayesi", duration=10, user_script=blank
                    )

                llm.assert_called_once()
                self.assertEqual(meta["source"], "llm")
                self.assertEqual(storyboard, data)

    def test_llm_speaker_ids_are_normalized_to_character_names(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = copy.deepcopy(self.load_fixture())
        for scene in data["scenes"]:
            for beat in scene["beats"]:
                if beat.get("speaker") == "Ali":
                    beat["speaker"] = "c1"
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ):
            storyboard, meta = plan_storyboard(prompt="x", duration=10)

        self.assertEqual(meta["source"], "llm")
        speakers = {
            beat.get("speaker")
            for scene in storyboard["scenes"]
            for beat in scene["beats"]
            if beat.get("speaker")
        }
        names = {c["name"] for c in storyboard["characters"]}
        self.assertTrue(speakers <= names, f"speaker ada çevrilmemiş: {speakers - names}")
        self.assertIn("Ali", speakers)

    def test_user_script_json_speaker_ids_are_normalized_to_names(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = copy.deepcopy(self.load_fixture())
        for scene in data["scenes"]:
            for beat in scene["beats"]:
                if beat.get("speaker") == "Ayşe":
                    beat["speaker"] = "c2"
        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ):
            storyboard, meta = plan_storyboard(
                prompt="x", duration=10, user_script=json.dumps(data)
            )

        self.assertEqual(meta["source"], "user_script")
        speakers = {
            beat.get("speaker")
            for scene in storyboard["scenes"]
            for beat in scene["beats"]
            if beat.get("speaker")
        }
        self.assertIn("Ayşe", speakers)
        self.assertNotIn("c2", speakers)

    def test_fallback_detects_dialogue_speakers_as_characters(self):
        from agent_app.storyboard.planner import plan_storyboard

        with self.settings(NVIDIA_TASK_MODELS={}):
            storyboard, meta = plan_storyboard(
                prompt="Ali: Merhaba Ayşe. Ayşe: Selam Ali, hava güzel.",
                duration=20,
            )

        self.assertEqual(meta["source"], "llm_fallback")
        names = [c["name"] for c in storyboard["characters"]]
        self.assertIn("Ali", names)
        self.assertIn("Ayşe", names)
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_fallback_splits_long_single_sentence_into_multiple_scenes(self):
        from agent_app.storyboard.planner import plan_storyboard

        long_prompt = (
            "Mobilyacı Süleyman sabah erkenden atölyesini açar tezgahın "
            "üzerindeki yarı bitmiş dolabı eline alır ve ustalıkla oyma "
            "işlerken içeriye bir müşteri girer ve schwierige Fragen stellt"
        )
        with self.settings(NVIDIA_TASK_MODELS={}):
            storyboard, meta = plan_storyboard(prompt=long_prompt, duration=30)

        self.assertEqual(meta["source"], "llm_fallback")
        beats = [b for scene in storyboard["scenes"] for b in scene["beats"]]
        self.assertGreaterEqual(len(storyboard["scenes"]), 2)
        self.assertGreaterEqual(len(beats), 2)
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_duration_without_shortfall_is_reported(self):
        from agent_app.storyboard.planner import plan_storyboard

        with self.settings(NVIDIA_TASK_MODELS={}):
            storyboard, meta = plan_storyboard(prompt="Ali yürür.", duration=10)

        self.assertEqual(meta["requested_duration"], 10.0)
        self.assertEqual(meta["actual_duration"], 10.0)
        self.assertIs(meta["duration_shortfall"], False)
        self.assertEqual(
            meta["actual_duration"],
            sum(scene["duration"] for scene in storyboard["scenes"]),
        )
        self.assertNotIn("daha kısa", meta["notes"])

    def test_llm_plan_with_short_duration_falls_back(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=60)

        self.assertEqual(meta["source"], "llm_fallback")
        self.assertIs(validate_storyboard(storyboard), storyboard)
        self.assertEqual(meta["actual_duration"], 30.0)
        self.assertIs(meta["duration_shortfall"], True)

    def test_llm_plan_with_excessive_duration_falls_back(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=5)

        self.assertEqual(meta["source"], "llm_fallback")
        self.assertIs(validate_storyboard(storyboard), storyboard)
        self.assertEqual(meta["actual_duration"], 5.0)
        self.assertIs(meta["duration_shortfall"], False)

    def test_llm_plan_with_near_requested_duration_is_accepted(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=10)

        self.assertEqual(meta["source"], "llm")
        self.assertEqual(storyboard, data)
        self.assertEqual(meta["requested_duration"], 10.0)
        self.assertEqual(meta["actual_duration"], 11.0)
        self.assertIs(meta["duration_shortfall"], False)

    def test_llm_plan_at_exact_lower_duration_boundary_is_accepted(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=22)

        self.assertEqual(meta["source"], "llm")
        self.assertEqual(storyboard, data)
        self.assertEqual(meta["requested_duration"], 22.0)
        self.assertEqual(meta["actual_duration"], 11.0)

    def test_llm_plan_at_exact_upper_duration_boundary_is_accepted(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=5.5)

        self.assertEqual(meta["source"], "llm")
        self.assertEqual(storyboard, data)
        self.assertEqual(meta["requested_duration"], 5.5)
        self.assertEqual(meta["actual_duration"], 11.0)

    def test_user_script_bypasses_llm(self):
        from agent_app.storyboard.planner import plan_storyboard

        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ):
            storyboard, meta = plan_storyboard(
                prompt="x",
                duration=10,
                user_script="Ali: Merhaba.\nDışarıda yağmur yağıyor.",
            )

        self.assertEqual(meta["source"], "user_script")
        self.assertIsNone(meta["model"])
        self.assertTrue(storyboard["scenes"])
        self.assertEqual(storyboard["scenes"][0]["beats"][0]["kind"], "dialogue")

    def test_user_script_json_is_used_as_is(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ):
            storyboard, meta = plan_storyboard(
                prompt="ignored", duration=60, user_script=json.dumps(data)
            )

        self.assertEqual(meta["source"], "user_script")
        self.assertEqual(storyboard["title"], data["title"])
        self.assertIsNone(meta["model"])
        self.assertEqual(meta["requested_duration"], 60.0)
        self.assertEqual(meta["actual_duration"], 11.0)
        self.assertIs(meta["duration_shortfall"], True)

    def test_user_script_json_is_not_rewritten(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        expected_text = data["scenes"][0]["beats"][0]["text"]
        with patch(
            "agent_app.views.llm_create_resilient",
            side_effect=AssertionError("LLM çağrılmamalı"),
        ):
            storyboard, meta = plan_storyboard(
                prompt="ignored", duration=10, user_script=json.dumps(data)
            )

        self.assertEqual(storyboard["scenes"][0]["beats"][0]["text"], expected_text)
        self.assertEqual(storyboard, data)
        self.assertEqual(meta["requested_duration"], 10.0)
        self.assertEqual(meta["actual_duration"], 11.0)
        self.assertIs(meta["duration_shortfall"], False)

    def test_llm_plan_is_validated(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response(json.dumps(data)),
        ) as llm:
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=10)

        self.assertEqual(meta["source"], "llm")
        self.assertTrue(meta["model"])
        self.assertEqual(storyboard, data)
        self.assertEqual(llm.call_args.kwargs["model"], meta["model"])

    def test_invalid_llm_output_falls_back(self):
        from agent_app.storyboard.planner import plan_storyboard

        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            return_value=self.llm_response("not json"),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=10)

        self.assertEqual(meta["source"], "llm_fallback")
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_llm_error_falls_back(self):
        from agent_app.storyboard.planner import plan_storyboard

        with patch(
            "agent_app.storyboard.planner._llm_create_resilient",
            side_effect=RuntimeError("LLM unavailable"),
        ):
            storyboard, meta = plan_storyboard(prompt="Bakkal", duration=10)

        self.assertEqual(meta["source"], "llm_fallback")
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_research_is_off_by_default(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.buildkit.search.search",
            side_effect=AssertionError("arama yapılmamalı"),
        ):
            with patch(
                "agent_app.storyboard.planner._llm_create_resilient",
                return_value=self.llm_response(json.dumps(data)),
            ):
                _, meta = plan_storyboard(
                    prompt="x", duration=10, user_script=None, research=False
                )

        self.assertEqual(meta["research"], [])

    def test_research_flag_calls_search(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        search_response = SimpleNamespace(
            results=[
                {
                    "title": "Bakkal tarihi",
                    "url": "https://example.com/bakkal",
                    "snippet": "LLM'e verilecek ek bağlam",
                    "provider": "test",
                }
            ]
        )
        with patch(
            "agent_app.buildkit.search.search", return_value=search_response
        ) as search:
            with patch(
                "agent_app.storyboard.planner._llm_create_resilient",
                return_value=self.llm_response(json.dumps(data)),
            ):
                _, meta = plan_storyboard(
                    prompt="Bakkal", duration=10, research=True
                )

        search.assert_called_once_with("Bakkal", count=5)
        self.assertEqual(
            meta["research"],
            [{"title": "Bakkal tarihi", "url": "https://example.com/bakkal"}],
        )

    def test_research_error_does_not_break_planning(self):
        from agent_app.storyboard.planner import plan_storyboard

        data = self.load_fixture()
        with patch(
            "agent_app.buildkit.search.search",
            side_effect=RuntimeError("search unavailable"),
        ):
            with patch(
                "agent_app.storyboard.planner._llm_create_resilient",
                return_value=self.llm_response(json.dumps(data)),
            ):
                storyboard, meta = plan_storyboard(
                    prompt="Bakkal", duration=10, research=True
                )

        self.assertEqual(meta["source"], "llm")
        self.assertEqual(meta["research"], [])
        self.assertEqual(storyboard, data)

    def test_fallback_storyboard_is_valid(self):
        from agent_app.storyboard.planner import fallback_storyboard

        storyboard = fallback_storyboard(
            "Gece bakkal sokağında Ali konuşur.",
            duration=10,
            style="cinematic-2d",
            language="tr",
        )

        self.assertIs(validate_storyboard(storyboard), storyboard)
        self.assertEqual(storyboard["scenes"][0]["time"], "night")
        self.assertEqual(storyboard["scenes"][0]["background"]["kind"], "shop")

        rounded = fallback_storyboard(
            "Beat 1. Beat 2. Beat 3. Beat 4. Beat 5. Beat 6. Beat 7. Beat 8",
            duration=1,
            style="cinematic-2d",
            language="tr",
        )
        self.assertIs(validate_storyboard(rounded), rounded)

    def test_fallback_is_deterministic(self):
        from agent_app.storyboard.planner import fallback_storyboard

        first = fallback_storyboard(
            "Sabah şehir uyanır.", duration=10, style="cinematic-2d", language="tr"
        )
        second = fallback_storyboard(
            "Sabah şehir uyanır.", duration=10, style="cinematic-2d", language="tr"
        )

        self.assertEqual(first, second)

    def test_structure_user_script_splits_dialogue_and_narration(self):
        from agent_app.storyboard.planner import structure_user_script

        storyboard = structure_user_script(
            "Ali: Merhaba.\nDışarıda yağmur yağıyor.",
            duration=10,
            style="cinematic-2d",
            language="tr",
        )
        beats = [
            beat for scene in storyboard["scenes"] for beat in scene["beats"]
        ]

        self.assertEqual(beats[0]["kind"], "dialogue")
        self.assertEqual(beats[0]["speaker"], "Ali")
        self.assertEqual(beats[1]["kind"], "narration")
        self.assertIs(validate_storyboard(storyboard), storyboard)

    def test_provider_uses_existing_storyboard_without_planning(self):
        from agent_app.storyboard.provider import StoryboardProvider

        data = self.load_fixture()
        job = self.provider_job({"storyboard": data})
        client = self.engine_client_double(data)
        with patch(
            "agent_app.storyboard.provider.plan_storyboard",
            side_effect=AssertionError("planner çağrılmamalı"),
        ):
            with patch(
                "agent_app.storyboard.provider.EngineClient", return_value=client
            ):
                result = StoryboardProvider().generate(job)

        self.assertEqual(result["storyboard"], data)

    def test_provider_plans_when_storyboard_missing(self):
        from agent_app.storyboard.provider import StoryboardProvider

        data = self.load_fixture()
        plan_meta = {
            "source": "llm",
            "model": "test-model",
            "research": [],
            "notes": "test",
        }
        job = self.provider_job(
            {"storyboard_script": "Ali: Merhaba.", "research": True, "style": "flat"}
        )
        client = self.engine_client_double(data)
        with patch(
            "agent_app.storyboard.provider.plan_storyboard",
            return_value=(data, plan_meta),
        ) as planner:
            with patch(
                "agent_app.storyboard.provider.EngineClient", return_value=client
            ):
                result = StoryboardProvider().generate(job)

        planner.assert_called_once_with(
            prompt=job.prompt,
            duration=job.duration,
            user_script="Ali: Merhaba.",
            research=True,
            style="flat",
        )
        self.assertEqual(result["plan"], plan_meta)
        self.assertEqual(result["storyboard"], data)


class EngineClientTests(SimpleTestCase):
    def setUp(self):
        self.EngineClient = EngineClient
        self.EngineError = EngineError
        self.EngineUnavailable = EngineUnavailable

    def response(self, status=200, payload=None, body=b"", content_type="application/json"):
        response = requests.Response()
        response.status_code = status
        response.url = "http://engine.test/v1/test"
        response.headers["Content-Type"] = content_type
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
        response._content = body
        response._content_consumed = True
        response.raw = Mock()
        return response

    def test_health_raises_engine_unavailable(self):
        client = self.EngineClient(base_url="http://engine.test", token="")
        with patch(
            "agent_app.storyboard.client.requests.request",
            side_effect=requests.ConnectionError("refused"),
        ):
            with self.assertRaises(self.EngineUnavailable):
                client.health()

    def test_health_returns_payload(self):
        payload = {
            "ok": True,
            "version": "1.0.0",
            "renderer": "storyboard-2d",
            "ffmpeg": True,
            "tts": ["piper"],
            "max_duration": 300,
        }
        client = self.EngineClient(base_url="http://engine.test/", token="")
        with patch(
            "agent_app.storyboard.client.requests.request",
            return_value=self.response(payload=payload),
        ) as get:
            self.assertEqual(client.health(), payload)
        self.assertEqual(
            get.call_args.args[:2], ("get", "http://engine.test/v1/health")
        )
        self.assertEqual(get.call_args.kwargs["timeout"], 30.0)

    def test_voices_returns_payload(self):
        payload = {
            "engines": ["piper"],
            "voices": [{"id": "tr_TR-dfki-medium", "engine": "piper"}],
        }
        client = self.EngineClient(base_url="http://engine.test", token="")
        with patch(
            "agent_app.storyboard.client.requests.request",
            return_value=self.response(payload=payload),
        ) as get:
            self.assertEqual(client.voices(), payload)
        self.assertEqual(
            get.call_args.args[:2], ("get", "http://engine.test/v1/voices")
        )

    def test_render_returns_job_id(self):
        storyboard = {"version": 1}
        client = self.EngineClient(base_url="http://engine.test", token="")
        with patch(
            "agent_app.storyboard.client.requests.request",
            return_value=self.response(status=202, payload={"job_id": "job-42"}),
        ) as post:
            self.assertEqual(client.render(storyboard), "job-42")
        self.assertEqual(
            post.call_args.args[:2], ("post", "http://engine.test/v1/render")
        )
        self.assertEqual(
            post.call_args.kwargs["json"],
            {
                "storyboard": storyboard,
                "fps": 24,
                "width": 1920,
                "height": 1080,
            },
        )

    def test_render_sends_engine_token_header(self):
        client = self.EngineClient(base_url="http://engine.test", token="secret")
        with patch(
            "agent_app.storyboard.client.requests.request",
            return_value=self.response(status=202, payload={"job_id": "job-42"}),
        ) as post:
            client.render({"version": 1})
        self.assertEqual(
            post.call_args.kwargs["headers"]["X-Engine-Token"], "secret"
        )

    def test_status_raises_engine_error_on_failure_response(self):
        client = self.EngineClient(base_url="http://engine.test", token="")
        with patch(
            "agent_app.storyboard.client.requests.request",
            return_value=self.response(status=500, payload={"error": "renderer boom"}),
        ):
            with self.assertRaisesRegex(self.EngineError, "renderer boom"):
                client.status("job-42")

    def test_client_does_not_own_a_persistent_session(self):
        client = self.EngineClient(base_url="http://engine.test", token="")

        self.assertFalse(hasattr(client, "session"))

    def test_fetch_video_writes_to_destination(self):
        client = self.EngineClient(base_url="http://engine.test", token="")
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "movie.mp4"
            with patch(
                "agent_app.storyboard.client.requests.request",
                return_value=self.response(
                    body=b"\x00\x00mp4-bytes", content_type="video/mp4"
                ),
            ) as get:
                result = client.fetch_video("job-42", destination)
            self.assertEqual(result, destination)
            self.assertEqual(destination.read_bytes(), b"\x00\x00mp4-bytes")
        self.assertEqual(
            get.call_args.args[:2],
            ("get", "http://engine.test/v1/render/job-42/video"),
        )
        self.assertTrue(get.call_args.kwargs["stream"])

    def test_fetch_video_uses_video_timeout(self):
        client = self.EngineClient(base_url="http://engine.test", token="", timeout=30)
        response = self.response(body=b"mp4", content_type="video/mp4")
        request = Mock(return_value=response)
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "movie.mp4"
            with patch.object(client, "_request", request):
                client.fetch_video("job-42", destination)

        effective_timeout = request.call_args.kwargs.get("timeout", client.timeout)
        self.assertEqual(effective_timeout, 300.0)

    def test_fetch_video_leaves_no_partial_file_on_failure(self):
        client = self.EngineClient(base_url="http://engine.test", token="")
        response = self.response(content_type="video/mp4")

        def interrupted_chunks(chunk_size):
            yield b"partial"
            raise requests.ConnectionError("connection dropped")

        response.iter_content = interrupted_chunks
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "movie.mp4"
            with patch(
                "agent_app.storyboard.client.requests.request",
                return_value=response,
            ):
                with self.assertRaises(self.EngineUnavailable):
                    client.fetch_video("job-42", destination)
            self.assertFalse(destination.exists())
            self.assertEqual(list(Path(temp_dir).iterdir()), [])


class StoryboardProviderTests(TestCase):
    def setUp(self):
        self.StoryboardProvider = StoryboardProvider
        self.EngineUnavailable = EngineUnavailable
        self.VideoProviderNotConfigured = VideoProviderNotConfigured
        self.StoryboardProvider.reset_health_cache()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.media_root = Path(self.temp_dir.name)
        self.config = {
            **settings.VIDEO_GENERATION,
            "media_root": str(self.media_root),
            "output_dir": "videos",
            "storyboard_engine_url": "http://engine.test",
            "storyboard_engine_token": "secret",
            "storyboard_timeout": 30,
        }
        self.settings_override = override_settings(VIDEO_GENERATION=self.config)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    def load_fixture(self):
        return json.loads(
            (FIXTURE_DIR / "storyboard_valid.json").read_text(encoding="utf-8")
        )

    def provider_job(self, meta=None):
        return SimpleNamespace(
            id="job-1",
            prompt="Bakkalın sabahı",
            duration=10,
            fps=24,
            width=1920,
            height=1080,
            meta=meta if meta is not None else {},
        )

    def manifest(self, storyboard, audio_engine="piper"):
        return {
            "renderer": "storyboard-2d",
            "fps": 24,
            "frames": 240,
            "duration": 10.0,
            "audio": {"engine": audio_engine, "enabled": audio_engine != "none"},
            "storyboard": storyboard,
        }

    def generate_with_engine_http_response(self, stage, status_code):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard})
        response = requests.Response()
        response.status_code = status_code
        response.url = "http://engine.test/v1/render"
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps({"error": "engine rejected request"}).encode(
            "utf-8"
        )
        response._content_consumed = True
        response.raw = Mock()

        with ExitStack() as stack:
            if stage != "render":
                stack.enter_context(
                    patch.object(EngineClient, "render", return_value="engine-job-1")
                )
            if stage == "fetch_video":
                stack.enter_context(
                    patch.object(
                        EngineClient,
                        "status",
                        return_value={
                            "status": "completed",
                            "manifest": self.manifest(storyboard),
                        },
                    )
                )
            stack.enter_context(
                patch(
                    "agent_app.storyboard.client.requests.request",
                    return_value=response,
                )
            )
            return self.StoryboardProvider(self.config).generate(job)

    def generate_with_statuses(self, job, statuses):
        with patch("agent_app.storyboard.provider.EngineClient") as client_class:
            client = client_class.return_value
            client.health.return_value = {"ok": True, "ffmpeg": True}
            client.render.return_value = "engine-job-1"
            client.status.side_effect = statuses

            def save_video(job_id, destination):
                Path(destination).write_bytes(b"mp4")
                return Path(destination)

            client.fetch_video.side_effect = save_video
            with patch("agent_app.storyboard.provider.time.sleep") as sleep:
                result = self.StoryboardProvider(self.config).generate(job)
        return result, client, sleep

    def test_generate_returns_renderer_and_storyboard(self):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard, "plan": {"source": "test"}})
        result, client, _ = self.generate_with_statuses(
            job,
            [
                {
                    "status": "completed",
                    "progress": 100,
                    "error": None,
                    "manifest": self.manifest(storyboard),
                }
            ],
        )

        output = (self.media_root / "videos" / "job-1.mp4").resolve()
        self.assertEqual(result["provider"], "storyboard")
        self.assertEqual(result["renderer"], "storyboard-2d")
        self.assertEqual(result["audio"]["engine"], "piper")
        self.assertEqual(result["storyboard"], storyboard)
        self.assertEqual(result["plan"], {"source": "test"})
        self.assertEqual(result["engine_job_id"], "engine-job-1")
        self.assertEqual(result["output"], str(output))
        self.assertEqual(result["relative_output"], str(Path("videos") / "job-1.mp4"))
        self.assertEqual(result["frames"], 240)
        self.assertEqual(result["duration"], 10.0)
        client.render.assert_called_once_with(
            storyboard, fps=24, width=1920, height=1080
        )
        client.fetch_video.assert_called_once_with("engine-job-1", output)

    def test_generate_uses_renderer_from_manifest(self):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard})
        manifest = self.manifest(storyboard)
        manifest["renderer"] = "storyboard-next"
        result, _, _ = self.generate_with_statuses(
            job,
            [
                {
                    "status": "completed",
                    "progress": 100,
                    "error": None,
                    "manifest": manifest,
                }
            ],
        )

        self.assertEqual(result["renderer"], "storyboard-next")

    def test_generate_audio_fallback_includes_truncated(self):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard})
        manifest = self.manifest(storyboard)
        del manifest["audio"]
        result, _, _ = self.generate_with_statuses(
            job,
            [
                {
                    "status": "completed",
                    "progress": 100,
                    "error": None,
                    "manifest": manifest,
                }
            ],
        )

        self.assertEqual(
            result["audio"],
            {"engine": "none", "enabled": False, "truncated": False},
        )

    def test_generate_does_not_repeat_health_probe(self):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard})
        _, client, _ = self.generate_with_statuses(
            job,
            [
                {
                    "status": "completed",
                    "progress": 100,
                    "error": None,
                    "manifest": self.manifest(storyboard),
                }
            ],
        )

        client.health.assert_not_called()

    def test_generate_fails_when_engine_unavailable(self):
        job = self.provider_job({"storyboard": self.load_fixture()})
        with patch("agent_app.storyboard.provider.EngineClient") as client_class:
            client = client_class.return_value
            client.render.side_effect = self.EngineUnavailable("refused")
            with self.assertRaises(self.VideoProviderNotConfigured):
                self.StoryboardProvider(self.config).generate(job)
            client.render.assert_called_once()
            client.status.assert_not_called()

    def test_generate_converts_render_auth_errors_to_not_configured(self):
        for status_code in (401, 403):
            with self.subTest(status_code=status_code):
                with self.assertRaises(self.VideoProviderNotConfigured):
                    self.generate_with_engine_http_response("render", status_code)

    def test_generate_converts_status_auth_error_to_not_configured(self):
        with self.assertRaises(self.VideoProviderNotConfigured):
            self.generate_with_engine_http_response("status", 401)

    def test_generate_converts_download_auth_error_to_not_configured(self):
        with self.assertRaises(self.VideoProviderNotConfigured):
            self.generate_with_engine_http_response("fetch_video", 401)

    def test_generate_keeps_engine_500_as_engine_error(self):
        with self.assertRaises(EngineError) as context:
            self.generate_with_engine_http_response("status", 500)

        self.assertIs(type(context.exception), EngineError)
        self.assertNotIsInstance(context.exception, self.VideoProviderNotConfigured)

    def test_generate_plans_when_storyboard_missing(self):
        storyboard = self.load_fixture()
        plan_meta = {"source": "llm", "model": "test-model"}
        job = self.provider_job(
            {"storyboard_script": "Ali: Merhaba.", "research": True, "style": "flat"}
        )
        with patch(
            "agent_app.storyboard.provider.plan_storyboard",
            return_value=(storyboard, plan_meta),
        ) as planner:
            result, client, _ = self.generate_with_statuses(
                job,
                [
                    {
                        "status": "completed",
                        "progress": 100,
                        "error": None,
                        "manifest": self.manifest(storyboard),
                    }
                ],
            )

        planner.assert_called_once_with(
            prompt=job.prompt,
            duration=job.duration,
            user_script="Ali: Merhaba.",
            research=True,
            style="flat",
        )
        client.render.assert_called_once_with(
            storyboard, fps=24, width=1920, height=1080
        )
        self.assertEqual(result["storyboard"], storyboard)
        self.assertEqual(result["plan"], plan_meta)

    def test_client_factory_uses_separate_video_timeout(self):
        self.config["storyboard_video_timeout"] = 321
        with patch("agent_app.storyboard.provider.EngineClient") as client_class:
            self.StoryboardProvider(self.config)._client()

        self.assertEqual(client_class.call_args.kwargs["timeout"], 30)
        self.assertEqual(client_class.call_args.kwargs["video_timeout"], 321)

    def test_available_returns_false_when_engine_down(self):
        with patch(
            "agent_app.storyboard.provider.EngineClient.health",
            side_effect=self.EngineUnavailable("down"),
        ):
            self.assertFalse(self.StoryboardProvider(self.config).available())

    def test_available_requires_ffmpeg(self):
        with patch(
            "agent_app.storyboard.provider.EngineClient.health",
            return_value={"ok": True, "ffmpeg": False},
        ):
            self.assertFalse(self.StoryboardProvider(self.config).available())

    def test_available_uses_short_timeout(self):
        with patch(
            "agent_app.storyboard.provider.EngineClient.health",
            return_value={"ok": True, "ffmpeg": True},
        ) as health:
            self.assertTrue(self.StoryboardProvider(self.config).available())
        self.assertLessEqual(health.call_args.kwargs["timeout"], 2.0)
        self.assertNotEqual(health.call_args.kwargs["timeout"], 30)

    def test_audio_engine_none_is_reported_honestly(self):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard})
        result, _, _ = self.generate_with_statuses(
            job,
            [
                {
                    "status": "completed",
                    "progress": 100,
                    "error": None,
                    "manifest": self.manifest(storyboard, audio_engine="none"),
                }
            ],
        )
        self.assertEqual(result["audio"], {"engine": "none", "enabled": False})

    def test_generate_rejects_invalid_storyboard(self):
        storyboard = self.load_fixture()
        storyboard["unknown"] = True
        job = self.provider_job({"storyboard": storyboard})
        with patch("agent_app.storyboard.provider.EngineClient") as client_class:
            with self.assertRaises(self.VideoProviderNotConfigured):
                self.StoryboardProvider(self.config).generate(job)
            client_class.assert_not_called()

    def test_edit_is_not_supported(self):
        with self.assertRaises(NotImplementedError):
            self.StoryboardProvider(self.config).edit(object(), "make it brighter")

    def test_health_cache_is_shared_and_resettable(self):
        with patch(
            "agent_app.storyboard.provider.EngineClient.health",
            return_value={"ok": True, "ffmpeg": True},
        ) as health:
            self.assertTrue(self.StoryboardProvider(self.config).available())
            self.assertTrue(self.StoryboardProvider(self.config).available())
            self.assertEqual(health.call_count, 1)
            self.StoryboardProvider.reset_health_cache()
            self.assertTrue(self.StoryboardProvider(self.config).available())
            self.assertEqual(health.call_count, 2)

    def test_generate_polls_until_completed(self):
        storyboard = self.load_fixture()
        job = self.provider_job({"storyboard": storyboard})
        result, client, sleep = self.generate_with_statuses(
            job,
            [
                {"status": "running", "progress": 25, "error": None, "manifest": None},
                {
                    "status": "completed",
                    "progress": 100,
                    "error": None,
                    "manifest": self.manifest(storyboard),
                },
            ],
        )
        self.assertEqual(client.status.call_count, 2)
        sleep.assert_called_once_with(2.0)
        self.assertEqual(result["engine_job_id"], "engine-job-1")

    def test_storyboard_provider_is_registered(self):
        from agent_app.video_generation import PROVIDER_CLASSES

        self.assertIs(PROVIDER_CLASSES["storyboard"], self.StoryboardProvider)


class StoryboardConfigurationTests(SimpleTestCase):
    def test_cfg_fallback_defaults_include_storyboard(self):
        from agent_app.video_generation import _cfg

        with patch("agent_app.video_generation._django_settings", None):
            config = _cfg()
        expected_order = ["storyboard", "openai", "stability", "replicate", "nvidia"]
        self.assertEqual(config["providers"], expected_order)
        self.assertEqual(config["provider_order"], expected_order)
        self.assertEqual(config["storyboard_engine_url"], "http://127.0.0.1:8791")
        self.assertEqual(config["storyboard_timeout"], 30)
        self.assertEqual(config["storyboard_video_timeout"], 300)

    def test_django_settings_include_storyboard_engine(self):
        self.assertIn("storyboard_engine_url", settings.VIDEO_GENERATION)
        self.assertIn("storyboard_engine_token", settings.VIDEO_GENERATION)
        self.assertIn("storyboard_timeout", settings.VIDEO_GENERATION)
        self.assertEqual(settings.VIDEO_GENERATION["storyboard_video_timeout"], 300)
        self.assertEqual(settings.VIDEO_GENERATION["provider_order"][0], "storyboard")

    def test_video_generation_import_survives_provider_import_failure(self):
        script = r'''
import builtins
import logging
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "emog_project.settings")
import django
django.setup()
logging.basicConfig(level=logging.WARNING)
original_import = builtins.__import__

def blocked_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "agent_app.storyboard.provider" or (
        name == "agent_app.storyboard" and "provider" in fromlist
    ):
        raise ImportError("forced provider import failure")
    return original_import(name, globals, locals, fromlist, level)

builtins.__import__ = blocked_import
import agent_app.video_generation as video_generation
assert "local" in video_generation.PROVIDER_CLASSES
'''
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            # Windows'ta cocuk proses stderr'i ANSI codepage ile yazar
            # (Turkce karakterler backslashreplace'e duser); UTF-8 zorla.
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        )

        self.assertEqual(
            completed.returncode,
            0,
            msg=completed.stdout + completed.stderr,
        )
        self.assertIn("Storyboard sağlayıcısı yüklenemedi", completed.stderr)
        self.assertIn("forced provider import failure", completed.stderr)


class VideoHonestyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(
            email="video-honesty@example.com", username="video-honesty"
        )
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.media_root = Path(self.temp_dir.name)
        self.config = {
            **settings.VIDEO_GENERATION,
            "offline": False,
            "media_root": str(self.media_root),
            "output_dir": "videos",
            "tts_enabled": False,
            "fps": 24,
            "max_duration": 300,
        }
        self.settings_override = override_settings(
            MEDIA_ROOT=self.media_root, VIDEO_GENERATION=self.config
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        StoryboardProvider.reset_health_cache()
        self.addCleanup(StoryboardProvider.reset_health_cache)

    def make_job(self, provider="local", duration=5, meta=None):
        return VideoJob.objects.create(
            user=self.user,
            prompt="Dürüst video testi",
            provider=provider,
            duration=duration,
            width=64,
            height=64,
            fps=24,
            format="mp4",
            meta=meta or {},
        )

    def fake_local_result(self, job):
        return {
            "provider": "local",
            "output": "",
            "duration": job.duration,
            "fps": job.fps,
            "frames": job.duration * job.fps,
        }

    def test_nvidia_provider_raises_not_configured(self):
        job = self.make_job(provider="nvidia")
        with patch(
            "agent_app.video_generation._local_generate",
            side_effect=self.fake_local_result,
        ):
            with self.assertRaises(VideoProviderNotConfigured):
                vg.NvidiaProvider(vg._cfg()).generate(job)

    def test_local_result_is_labeled_placeholder(self):
        job = self.make_job(provider="local")
        with patch(
            "agent_app.video_generation._local_generate",
            side_effect=self.fake_local_result,
        ):
            finished = vg._run_generation_impl(str(job.id))

        self.assertEqual(finished.status, "completed", finished.error)
        self.assertEqual(finished.result["renderer"], "placeholder-slideshow")
        self.assertEqual(finished.meta["renderer"], "placeholder-slideshow")
        self.assertEqual(finished.meta["placeholder_reason"], "explicit_local")
        self.assertNotIn("fallback_from", finished.meta)
        self.assertEqual(
            finished.result["notice"],
            "Yalnızca renk ve metin içeren geçici önizleme.",
        )

    def test_provider_failure_records_fallback_meta(self):
        job = self.make_job(provider="replicate")
        with patch.object(vg.ReplicateProvider, "available", return_value=True):
            with patch.object(
                vg.ReplicateProvider,
                "generate",
                side_effect=RuntimeError("provider boom"),
            ):
                with patch(
                    "agent_app.video_generation._local_generate",
                    side_effect=self.fake_local_result,
                ):
                    finished = vg._run_generation_impl(str(job.id))

        self.assertEqual(finished.status, "completed", finished.error)
        self.assertEqual(finished.meta["fallback_from"], "replicate")
        self.assertNotEqual(finished.meta["fallback_from"], "local")
        self.assertEqual(
            finished.meta["fallback_reason"], "RuntimeError: provider boom"
        )
        self.assertEqual(finished.meta["renderer"], "placeholder-slideshow")
        self.assertEqual(finished.meta["placeholder_reason"], "provider_error")

    def test_double_provider_failure_does_not_record_fallback(self):
        job = self.make_job(provider="replicate")
        with patch.object(vg.ReplicateProvider, "available", return_value=True):
            with patch.object(
                vg.ReplicateProvider,
                "generate",
                side_effect=RuntimeError("provider boom"),
            ):
                with patch(
                    "agent_app.video_generation._local_generate",
                    side_effect=RuntimeError("local boom"),
                ):
                    finished = vg._run_generation_impl(str(job.id))

        self.assertEqual(finished.status, "failed")
        self.assertEqual(finished.error, "RuntimeError: local boom")
        self.assertEqual(finished.provider, "replicate")
        self.assertNotIn("fallback_from", finished.meta)
        self.assertNotIn("fallback_reason", finished.meta)
        self.assertNotIn("placeholder_reason", finished.meta)
        self.assertIsNone(finished.meta.get("renderer"))
        self.assertEqual(finished.output_path, "")

    def test_not_configured_job_fails_without_local_fallback(self):
        for provider_available in (True, False):
            with self.subTest(provider_available=provider_available):
                job = self.make_job(provider="nvidia")
                with patch.object(
                    vg.NvidiaProvider,
                    "available",
                    return_value=provider_available,
                ):
                    with patch(
                        "agent_app.video_generation._local_generate",
                        side_effect=self.fake_local_result,
                    ) as local_generate:
                        finished = vg._run_generation_impl(str(job.id))

                self.assertEqual(finished.status, "failed")
                self.assertIs(finished.meta["not_configured"], True)
                self.assertEqual(finished.meta["provider_requested"], "nvidia")
                self.assertIsNone(finished.meta["renderer"])
                self.assertNotIn("fallback_from", finished.meta)
                self.assertEqual(finished.output_path, "")
                self.assertNotEqual(finished.provider, "local")
                self.assertIsNotNone(finished.finished_at)
                local_generate.assert_not_called()

    def test_storyboard_health_connection_error_is_in_job_error(self):
        job = self.make_job(provider="storyboard")
        with patch(
            "agent_app.storyboard.client.requests.request",
            side_effect=requests.ConnectionError("connection refused"),
        ):
            with patch(
                "agent_app.video_generation._local_generate",
                side_effect=self.fake_local_result,
            ) as local_generate:
                finished = vg._run_generation_impl(str(job.id))

        self.assertEqual(finished.status, "failed")
        self.assertIs(finished.meta["not_configured"], True)
        self.assertIn("storyboard motoru erişilebilir değil", finished.error)
        self.assertIn("connection refused", finished.error)
        self.assertEqual(finished.output_path, "")
        local_generate.assert_not_called()

    def test_storyboard_health_auth_error_is_in_job_error(self):
        job = self.make_job(provider="storyboard")
        response = requests.Response()
        response.status_code = 401
        response.url = "http://engine.test/v1/health"
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps({"error": "invalid engine token"}).encode(
            "utf-8"
        )
        response._content_consumed = True
        response.raw = Mock()
        with patch(
            "agent_app.storyboard.client.requests.request", return_value=response
        ):
            with patch(
                "agent_app.video_generation._local_generate",
                side_effect=self.fake_local_result,
            ) as local_generate:
                finished = vg._run_generation_impl(str(job.id))

        self.assertEqual(finished.status, "failed")
        self.assertIs(finished.meta["not_configured"], True)
        self.assertIn("token", finished.error.lower())
        self.assertIn("yapılandırması hatalı", finished.error)
        self.assertIn("HTTP 401", finished.error)
        self.assertEqual(finished.output_path, "")
        local_generate.assert_not_called()

    def test_storyboard_provider_is_preferred_when_engine_is_healthy(self):
        config = {
            **vg._cfg(),
            "providers": ["storyboard", "nvidia", "local"],
            "provider_order": ["storyboard", "nvidia", "local"],
        }
        with patch(
            "agent_app.storyboard.provider.EngineClient.health",
            return_value={"ok": True, "ffmpeg": True},
        ):
            self.assertEqual(vg._select_provider_name(config), "storyboard")

    def test_long_duration_keeps_reasonable_fps(self):
        for duration, expected_fps in ((180, 20), (300, 12)):
            with self.subTest(duration=duration):
                job = self.make_job(provider="local", duration=duration)
                frame = Mock()
                with patch(
                    "agent_app.video_generation._make_frame", return_value=frame
                ):
                    with patch("imageio.get_writer", return_value=Mock()):
                        with patch("numpy.asarray", return_value=[]):
                            result = vg._local_generate(job)

                self.assertEqual(job.fps, expected_fps)
                self.assertGreaterEqual(job.fps, 12)
                self.assertLessEqual(job.fps * job.duration, 3600)
                self.assertEqual(result["fps"], expected_fps)
                self.assertEqual(result["frames"], 3600)

    def test_select_provider_returns_empty_when_none_available(self):
        config = {
            **vg._cfg(),
            "provider_order": ["storyboard", "nvidia"],
        }
        with patch.object(vg.StoryboardProvider, "available", return_value=False):
            with patch.object(vg.NvidiaProvider, "available", return_value=False):
                self.assertEqual(vg._select_provider_name(config), "")

        job = self.make_job(provider="")
        with patch("agent_app.video_generation._select_provider_name", return_value=""):
            with patch("agent_app.video_generation.get_provider") as get_provider:
                finished = vg._run_generation_impl(str(job.id))

        get_provider.assert_not_called()
        self.assertEqual(finished.status, "failed")
        self.assertIs(finished.meta["not_configured"], True)
        self.assertEqual(finished.meta["provider_requested"], "")
        self.assertNotIn("fallback_from", finished.meta)

    def test_local_is_not_in_default_provider_order(self):
        self.assertNotIn("local", vg._cfg()["provider_order"])
        self.assertNotIn("local", vg._cfg()["providers"])
        with patch.object(vg.LocalProvider, "available", return_value=True) as available:
            self.assertEqual(
                vg._select_provider_name({"provider_order": ["local"]}), ""
            )
        available.assert_not_called()
        self.assertIn("local", vg.available_providers(vg._cfg()))

    def test_chat_messages_distinguish_real_video_from_placeholder(self):
        from agent_app import chat_media

        cases = (
            (
                "storyboard-2d",
                "Storyboard videosu üretildi:",
                "seslendirme: piper",
            ),
            (
                "placeholder-slideshow",
                "Geçici önizleme üretildi",
                "gerçek video üretilmedi",
            ),
        )
        for renderer, expected_reply, expected_detail in cases:
            with self.subTest(renderer=renderer):
                job = self.make_job(provider="storyboard")
                job.status = "completed"
                job.meta = {
                    "renderer": renderer,
                    "audio": {"engine": "piper", "enabled": True},
                }
                intent = {
                    "type": "generate_video",
                    "prompt": "Bakkal hikâyesi",
                    "mode": "generate",
                }
                with patch(
                    "agent_app.chat_media.detect_chat_generation_intent",
                    return_value=intent,
                ):
                    with patch(
                        "agent_app.chat_media._run_video_job", return_value=job
                    ):
                        response = chat_media.maybe_handle_chat_generation(
                            SimpleNamespace(id="conversation-1"),
                            self.user,
                            "Bakkal hikâyesi videosu üret",
                        )

                self.assertIn(expected_reply, response["reply"])
                self.assertIn(expected_detail, response["reply"])

    def test_chat_placeholder_message_explains_reason(self):
        from agent_app import chat_media

        cases = (
            ("explicit_local", "Sebep: yerel önizleme açıkça istendi."),
            (
                "provider_error",
                "Sebep: video sağlayıcısı hatası nedeniyle yerel önizlemeye geçildi.",
            ),
        )
        for reason, expected_detail in cases:
            with self.subTest(reason=reason):
                job = self.make_job(provider="local")
                job.status = "completed"
                job.meta = {
                    "renderer": "placeholder-slideshow",
                    "placeholder_reason": reason,
                }
                intent = {
                    "type": "generate_video",
                    "prompt": "Bakkal hikâyesi",
                    "mode": "generate",
                }
                with patch(
                    "agent_app.chat_media.detect_chat_generation_intent",
                    return_value=intent,
                ):
                    with patch(
                        "agent_app.chat_media._run_video_job", return_value=job
                    ):
                        response = chat_media.maybe_handle_chat_generation(
                            SimpleNamespace(id="conversation-1"),
                            self.user,
                            "Bakkal hikâyesi videosu üret",
                        )

                self.assertIn("gerçek video üretilmedi", response["reply"])
                self.assertIn(expected_detail, response["reply"])


class VideoEndpointTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(
            email="video-endpoint@example.com", username="video-endpoint"
        )
        self.other_user = User.objects.create(
            email="video-other@example.com", username="video-other"
        )
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.media_root = Path(self.temp_dir.name)
        self.settings_override = override_settings(
            MEDIA_ROOT=self.media_root,
            VIDEO_GENERATION={
                **settings.VIDEO_GENERATION,
                "offline": True,
                "media_root": str(self.media_root),
                "output_dir": "videos",
                "tts_enabled": False,
            },
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.feature_override = patch(
            "agent_app.permissions.feature_enabled", return_value=True
        )
        self.feature_override.start()
        self.addCleanup(self.feature_override.stop)
        self.client.cookies["emog_at"] = tokens.create_access_token(self.user)

    def post_generate(self, payload, *, form=False):
        payload = {**payload, "sync": True}
        with patch(
            "agent_app.video_views._call_run",
            side_effect=lambda job_id: VideoJob.objects.get(pk=job_id),
        ):
            if form:
                response = self.client.post("/api/video/generate/", data=payload)
            else:
                response = self.client.post(
                    "/api/video/generate/",
                    data=json.dumps(payload),
                    content_type="application/json",
                )
        self.assertEqual(response.status_code, 200, response.content)
        return VideoJob.objects.get(pk=response.json()["id"])

    def test_generate_accepts_storyboard_script(self):
        job = self.post_generate(
            {"prompt": "x", "storyboard_script": "Ali: Merhaba"}
        )
        self.assertEqual(job.meta["storyboard_script"], "Ali: Merhaba")

    def test_generate_accepts_research_flag(self):
        for value in (True, False):
            with self.subTest(value=value):
                job = self.post_generate({"prompt": "x", "research": value})
                self.assertIs(job.meta["research"], value)

    def test_generate_accepts_tts_flag(self):
        for value in (True, False):
            with self.subTest(value=value):
                job = self.post_generate({"prompt": "x", "tts": value})
                self.assertIs(job.meta["tts"], value)

    def test_generate_requires_auth(self):
        response = Client().post(
            "/api/video/generate/",
            data=json.dumps({"prompt": "x"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401, response.content)

    def test_job_detail_exposes_renderer(self):
        job = VideoJob.objects.create(
            user=self.user,
            prompt="x",
            status="completed",
            meta={
                "renderer": "storyboard-2d",
                "audio": {"engine": "piper", "enabled": True},
            },
        )
        other_job = VideoJob.objects.create(user=self.other_user, prompt="private")

        response = self.client.get(f"/api/video/{job.id}/")
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()["job"]
        self.assertEqual(payload["renderer"], "storyboard-2d")
        self.assertEqual(
            payload["audio"], {"engine": "piper", "enabled": True}
        )
        self.assertEqual(payload["meta"]["renderer"], "storyboard-2d")
        self.assertEqual(
            self.client.get(f"/api/video/{other_job.id}/").status_code, 404
        )

    def test_generate_accepts_storyboard_script_as_form_data(self):
        job = self.post_generate(
            {
                "prompt": "x",
                "storyboard_script": "Ali: Merhaba",
                "research": "on",
                "tts": "on",
            },
            form=True,
        )
        self.assertEqual(job.meta["storyboard_script"], "Ali: Merhaba")
        self.assertIs(job.meta["research"], True)
        self.assertIs(job.meta["tts"], True)

    def test_generate_normalizes_style_and_stores_voice(self):
        job = self.post_generate(
            {"prompt": "x", "style": "not-a-style", "voice": "tr-test"}
        )
        self.assertEqual(job.meta["style"], "cinematic-2d")
        self.assertEqual(job.meta["voice"], "tr-test")

    def test_studio_form_has_research_checkbox_unchecked(self):
        source = (
            Path(__file__).resolve().parent
            / "templates"
            / "agent_app"
            / "studio.html"
        ).read_text(encoding="utf-8")
        match = re.search(
            r'<input\b[^>]*\bid="media-video-research"[^>]*>', source
        )
        self.assertIsNotNone(match)
        self.assertIn('type="checkbox"', match.group(0))
        self.assertIn('name="research"', match.group(0))
        self.assertNotRegex(match.group(0), r"\bchecked\b")

    def test_studio_video_result_distinguishes_real_and_placeholder(self):
        source = (
            Path(__file__).resolve().parent
            / "templates"
            / "agent_app"
            / "studio.html"
        ).read_text(encoding="utf-8")
        result_block = source.split("function showVideoResult(job) {", 1)[1].split(
            "function showImageResult", 1
        )[0]
        self.assertIn("gerçek video üretilmedi", result_block)
        self.assertIn("Storyboard videosu üretildi", result_block)
        self.assertIn("placeholder-slideshow", result_block)
        self.assertIn("storyboard-2d", result_block)
        self.assertIn("placeholder_reason", result_block)
        self.assertIn("Sebep: yerel önizleme açıkça istendi.", result_block)
        self.assertIn(
            "Sebep: video sağlayıcısı hatası nedeniyle yerel önizlemeye geçildi.",
            result_block,
        )

        submit_block = source.split("async function submitVideoGenerate(e) {", 1)[
            1
        ].split("async function submitVideoEdit", 1)[0]
        self.assertIn("String(job.status).toLowerCase() === 'failed'", submit_block)
        self.assertIn("'Hata: ' + (job.error", submit_block)
