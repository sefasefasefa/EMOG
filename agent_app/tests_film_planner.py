import builtins
import copy
import json
import math
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from agent_app.film_world import (
    MAX_ENTITY_SNAPSHOTS,
    apply_world_entity_patch,
)
from agent_app.models import (
    FilmProject,
    FilmSequence,
    FilmShot,
    Scene,
    SceneAsset,
    SceneBinding,
    SceneNode,
    User,
    WorldAsset,
    WorldEntity,
    WorldEntityStateRevision,
)


def empty_plan():
    return {
        "entities": [],
        "scene_updates": {},
        "timeline_actions": [],
        "notes": [],
    }


def entity_plan(name="Arda", patch=None, **scene_updates):
    return {
        "entities": [
            {
                "name": name,
                "kind": "character",
                "state_patch": patch or {},
            }
        ],
        "scene_updates": scene_updates,
        "timeline_actions": [],
        "notes": ["offline test"],
    }


class FilmPlannerValidationTests(SimpleTestCase):
    @staticmethod
    def _snapshot_with(*names):
        """A bounded continuity snapshot holding the given canonical names."""
        return {
            "entities": [
                {"id": f"entity-{index}", "name": name, "state": {}}
                for index, name in enumerate(names)
            ]
        }

    def test_validate_plan_accepts_minimal_plan_and_returns_a_copy(self):
        from agent_app.film_planner import validate_plan

        plan = empty_plan()
        validated = validate_plan(plan)
        self.assertEqual(validated, plan)
        self.assertIsNot(validated, plan)
        validated["notes"].append("changed")
        self.assertEqual(plan["notes"], [])

    def test_plan_schema_accepts_a_closed_optional_suggestions_array(self):
        from agent_app.film_planner import validate_plan

        valid = {
            **empty_plan(),
            "suggestions": [
                {"name": "Arda", "kind": "character", "label": "x"}
            ],
        }
        self.assertEqual(validate_plan(valid), valid)
        invalid_suggestions = (
            [{"name": "Arda", "kind": "character", "extra": 1}],
            [{"name": "Arda", "kind": "nope"}],
        )
        for suggestions in invalid_suggestions:
            with self.subTest(suggestions=suggestions), self.assertRaises(ValueError):
                validate_plan({**empty_plan(), "suggestions": suggestions})
        with self.assertRaises(ValueError):
            validate_plan({**empty_plan(), "surprise": []})

    def test_plan_schema_rejects_more_than_three_suggestions(self):
        from agent_app.film_planner import validate_plan

        suggestions = [
            {"name": f"Arda{index}", "kind": "character", "label": "x"}
            for index in range(4)
        ]
        valid = {**empty_plan(), "suggestions": suggestions[:3]}
        self.assertEqual(validate_plan(valid), valid)
        with self.assertRaises(ValueError):
            validate_plan({**empty_plan(), "suggestions": suggestions})

    def test_validate_plan_rejects_free_form_missing_and_extra_root_fields(self):
        from agent_app.film_planner import validate_plan

        cases = [
            "make Arda taller",
            [],
            None,
            {},
            {"entities": "bad"},
            {**empty_plan(), "raw_llm_text": "ignored"},
        ]
        for plan in cases:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                validate_plan(plan)

    def test_validate_plan_rejects_malformed_entities_and_nested_state(self):
        from agent_app.film_planner import validate_plan

        valid_entity = {
            "name": "Arda",
            "kind": "character",
            "state_patch": {"identity": {"name": "Arda"}},
        }
        cases = [
            [None],
            [{"name": "Arda", "kind": "character"}],
            [{**valid_entity, "extra": True}],
            [{**valid_entity, "name": ""}],
            [{**valid_entity, "kind": "unknown"}],
            [{**valid_entity, "state_patch": "red shirt"}],
            [{**valid_entity, "state_patch": {"identity": "Arda"}}],
            [{**valid_entity, "state_patch": {"unknown_section": {}}}],
            [{**valid_entity, "state_patch": {"transform": {"position": [0, 1]}}}],
            [{**valid_entity, "state_patch": {"model": {"primary_asset_id": ""}}}],
            [{**valid_entity, "locked_fields": "face"}],
            [{**valid_entity, "locked_fields": [1]}],
        ]
        for entities in cases:
            plan = {**empty_plan(), "entities": entities}
            with self.subTest(entities=entities), self.assertRaises(ValueError):
                validate_plan(plan)

    def test_validate_plan_rejects_malformed_scene_updates(self):
        from agent_app.film_planner import validate_plan

        cases = [
            [],
            {"unexpected": {}},
            {"name": 7},
            {"camera": []},
            {"camera": {"position": [0, 1]}},
            {"camera": {"position": [0, 1, 2], "unexpected": True}},
            {"camera": {"fov": math.nan}},
            {"environment": {"fog": {"density": "dense"}}},
        ]
        for updates in cases:
            plan = {**empty_plan(), "scene_updates": updates}
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                validate_plan(plan)

    def test_validate_plan_rejects_unknown_or_malformed_timeline_actions(self):
        from agent_app.film_planner import validate_plan

        valid_action = {
            "time": 0.5,
            "action": "wave",
            "target": "Arda",
            "params": {},
        }
        cases = [
            [None],
            [{"time": 0.5, "action": "wave", "target": "Arda"}],
            [{**valid_action, "extra": "not-allowed"}],
            [{**valid_action, "action": "rewrite_world"}],
            [{**valid_action, "action": ""}],
            [{**valid_action, "target": ""}],
            [{**valid_action, "time": True}],
            [{**valid_action, "time": -1}],
            [{**valid_action, "time": math.inf}],
            [{**valid_action, "params": []}],
            [{**valid_action, "params": {"unexpected": 1}}],
            [
                {
                    **valid_action,
                    "action": "jump",
                    "params": {"force": [0, 1], "duration": 0.2},
                }
            ],
        ]
        for actions in cases:
            plan = {**empty_plan(), "timeline_actions": actions}
            with self.subTest(actions=actions), self.assertRaises(ValueError):
                validate_plan(plan)

    def test_manual_validation_matches_jsonschema_rejection_without_dependency(self):
        from agent_app.film_planner import validate_plan

        real_import = builtins.__import__

        def without_jsonschema(name, *args, **kwargs):
            if name == "jsonschema":
                raise ImportError("jsonschema disabled for test")
            return real_import(name, *args, **kwargs)

        invalid = {
            **empty_plan(),
            "timeline_actions": [
                {
                    "time": 0,
                    "action": "wave",
                    "target": "Arda",
                    "params": {},
                    "extra": True,
                }
            ],
        }
        with mock.patch("builtins.__import__", side_effect=without_jsonschema):
            self.assertEqual(validate_plan(empty_plan()), empty_plan())
            with self.assertRaises(ValueError):
                validate_plan(invalid)

    def test_nested_payload_validation_parity_with_and_without_jsonschema(self):
        from agent_app.film_planner import validate_plan

        valid_patches = [
            {
                "identity": {
                    "face": {
                        "shape": "round",
                        "features": {"freckles": True, "custom_tag": "scar"},
                    },
                    "body_proportions": {
                        "build": "medium",
                        "measurements": {"height": 1.8, "custom_ratio": 0.5},
                    },
                },
                "appearance": {
                    "colors": {"shirt": [1, 0, 0, 1], "accent": "#fff"},
                    "outfit": {
                        "tshirt": {
                            "color": "red",
                            "details": {"custom_print": "moon"},
                        }
                    },
                },
                "props": {"custom_phone": {"state": "on"}},
                "skeleton": {
                    "pose": {"custom_bone": {"rotation": [0, 0.5, 0]}},
                    "bones": [{"name": "root", "head": [0, 0, 0]}],
                },
                "animation": {
                    "pose": {"custom_bone": {"rotation": [0, 0.5, 0]}},
                    "keyframes": [
                        {
                            "time": 0,
                            "node_id": "node-1",
                            "params": {},
                            "transform": {"position": [0, 1, 0]},
                            "pose": {"custom_bone": {"rotation": [0, 0.5, 0]}},
                            "physics": {
                                "constraints": [
                                    {
                                        "type": "fixed",
                                        "target": "custom_bone",
                                        "limits": {"min": -1, "max": 1},
                                    }
                                ]
                            },
                        }
                    ],
                },
                "physics": {
                    "constraints": [
                        {"type": "fixed", "limits": {"min": -1, "max": 1}}
                    ]
                },
            }
        ]
        invalid_patches = [
            {"identity": {"face": {"shape": "round", "unexpected": True}}},
            {"identity": {"body_proportions": {"measurements": {"height": "tall"}}}},
            {"appearance": {"outfit": {"tshirt": {"color": "red", "unexpected": True}}}},
            {"appearance": {"hair": {"color": {}}}},
            {"skeleton": {"pose": {"hand_r": {"rotation": [0, 1]}}}},
            {"skeleton": {"bones": [{"name": "root", "unexpected": True}]}},
            {"animation": {"pose": {"hand_r": {"unexpected": True}}}},
            {"animation": {"keyframes": [{"unexpected": True}]}},
            {"animation": {"keyframes": [{"time": 0, "unexpected": True}]}},
            {
                "animation": {
                    "keyframes": [
                        {
                            "time": 0,
                            "physics": {
                                "constraints": [{"type": "fixed", "unexpected": True}]
                            },
                        }
                    ]
                }
            },
            {"physics": {"constraints": [{"unexpected": True}]}},
            {"physics": {"constraints": [{"type": "fixed", "limits": {"min": "bad"}}]}},
            {"props": {"phone_01": {"asset_id": ""}}},
            {"render": {"material": {"texture_asset_id": ""}}},
        ]

        real_import = builtins.__import__

        def without_jsonschema(name, *args, **kwargs):
            if name == "jsonschema":
                raise ImportError("jsonschema disabled for test")
            return real_import(name, *args, **kwargs)

        for patch in valid_patches:
            plan = entity_plan(patch=patch)
            with self.subTest(valid_patch=patch):
                self.assertEqual(validate_plan(plan), plan)
                with mock.patch("builtins.__import__", side_effect=without_jsonschema):
                    self.assertEqual(validate_plan(plan), plan)
        for patch in invalid_patches:
            plan = entity_plan(patch=patch)
            with self.subTest(invalid_patch=patch):
                with self.assertRaises(ValueError):
                    validate_plan(plan)
                with mock.patch("builtins.__import__", side_effect=without_jsonschema):
                    with self.assertRaises(ValueError):
                        validate_plan(plan)

    def test_every_object_schema_declares_additional_properties(self):
        from agent_app.film_planner import PLAN_SCHEMA

        open_objects = []

        def walk(node, path):
            if isinstance(node, dict):
                types = node.get("type")
                types = types if isinstance(types, list) else [types]
                if "object" in types and "additionalProperties" not in node:
                    open_objects.append(path)
                for key, value in node.items():
                    walk(value, f"{path}.{key}")
            elif isinstance(node, list):
                for index, value in enumerate(node):
                    walk(value, f"{path}[{index}]")

        walk(PLAN_SCHEMA, "plan")
        self.assertEqual(open_objects, [])

    def test_fallback_is_deterministic_for_name_color_and_phone_details(self):
        from agent_app.film_planner import build_fallback_plan

        message = (
            'Arda kırmızı tişört giyiyor, telefonu açıyor; '
            'ekranda anneden "Neredesin?" mesajı var'
        )
        expected = {
            "entities": [
                {
                    "name": "Arda",
                    "kind": "character",
                    "state_patch": {
                        "appearance": {"outfit": {"tshirt": "red"}},
                        "props": {
                            "phone_01": {
                                "state": "on",
                                "screen": {
                                    "app": "messages",
                                    "from": "Anne",
                                    "text": "Neredesin?",
                                },
                            }
                        },
                    },
                }
            ],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
            "suggestions": [
                {
                    "name": "Neredesin",
                    "kind": "character",
                    "label": "Neredesin karakterini sahneye ekle",
                }
            ],
        }
        first = build_fallback_plan(message, self._snapshot_with("Arda"), None)
        second = build_fallback_plan(message, self._snapshot_with("Arda"), None)
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)

    def test_fallback_negation_does_not_cross_clause_boundaries(self):
        from agent_app.film_planner import build_fallback_plan

        for message in (
            "Arda telefonu açık, mesaj yok",
            "Arda telefonu açık ve mesaj yok",
        ):
            with self.subTest(message=message):
                plan = build_fallback_plan(message, self._snapshot_with("Arda"), None)
                self.assertEqual(len(plan["entities"]), 1)
                self.assertEqual(
                    plan["entities"][0]["state_patch"],
                    {"props": {"phone_01": {"state": "on"}}},
                )

        plan = build_fallback_plan(
            "telefonu yok, Arda kırmızı tişört giyiyor",
            self._snapshot_with("Arda"),
            None,
        )
        self.assertEqual(len(plan["entities"]), 1)
        self.assertEqual(
            plan["entities"][0]["state_patch"],
            {"appearance": {"outfit": {"tshirt": "red"}}},
        )

    def test_fallback_hayir_negates_a_phone_edit(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "Arda telefonu açık hayır", self._snapshot_with("Arda"), None
        )

        self.assertEqual(plan["entities"], [])

    def test_fallback_phone_text_does_not_mistake_neredesin_for_red(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            'Karakter Arda telefonu açıyor, ekranda "Neredesin?" yazıyor',
            {"entities": []},
            None,
        )
        patch = plan["entities"][0]["state_patch"]
        self.assertNotIn("appearance", patch)
        self.assertEqual(patch["props"]["phone_01"]["state"], "on")
        self.assertEqual(
            patch["props"]["phone_01"]["screen"]["text"], "Neredesin?"
        )

    def test_fallback_resolves_name_from_continuity_snapshot(self):
        from agent_app.film_planner import build_fallback_plan

        snapshot = {
            "entities": [
                {"id": "entity-1", "name": "Arda", "state": {}},
                {"id": "entity-2", "name": "Leyla", "state": {}},
            ]
        }
        plan = build_fallback_plan("Leyla'nın tişörtü mavi olsun", snapshot, None)
        self.assertEqual(len(plan["entities"]), 1)
        self.assertEqual(plan["entities"][0]["name"], "Leyla")
        self.assertEqual(
            plan["entities"][0]["state_patch"],
            {"appearance": {"outfit": {"tshirt": "blue"}}},
        )

    def test_fallback_unsupported_or_negated_text_returns_empty_plan(self):
        from agent_app.film_planner import build_fallback_plan

        cases = (
            ("Mesaj yok", ["Mesaj"]),
            ("Arda", ["Arda"]),
            ("Hello world", ["Hello"]),
            ("Arda kırmızı", ["Arda"]),
            ("Arda telefonunda mesaj yok", ["Arda"]),
            ("Arda telefonu açmıyor", ["Arda"]),
        )
        for message, expected_names in cases:
            with self.subTest(message=message):
                plan = build_fallback_plan(message, {"entities": []}, None)
                body = {
                    key: value for key, value in plan.items() if key != "suggestions"
                }
                self.assertEqual(body, empty_plan())
                self.assertEqual(
                    [suggestion["name"] for suggestion in plan["suggestions"]],
                    expected_names,
                )

    def test_fallback_name_matching_is_boundary_safe(self):
        from agent_app.film_planner import build_fallback_plan

        # A shorter snapshot name must not be selected for a longer, different
        # word, and the longer word must not be turned into a new entity.
        cases = [
            (["Ar", "Arda", "Ley"], "Ardahan'ın tişörtü mavi olsun", "Ardahan"),
            (["Ley"], "Leyla'nın tişörtü mavi olsun", "Leyla"),
        ]
        for names, message, expected_suggestion in cases:
            snapshot = {
                "entities": [
                    {"id": f"entity-{index}", "name": name, "state": {}}
                    for index, name in enumerate(names)
                ]
            }
            with self.subTest(message=message):
                plan = build_fallback_plan(message, snapshot, None)
                body = {
                    key: value for key, value in plan.items() if key != "suggestions"
                }
                self.assertEqual(body, empty_plan())
                self.assertEqual(
                    [suggestion["name"] for suggestion in plan["suggestions"]],
                    [expected_suggestion],
                )

    def test_fallback_existing_snapshot_name_edit_uses_the_exact_name(self):
        from agent_app.film_planner import build_fallback_plan

        snapshot = self._snapshot_with("Arda", "Ardahan")
        plan = build_fallback_plan(
            "Ardahan kırmızı tişört giyiyor", snapshot, None
        )
        self.assertEqual(len(plan["entities"]), 1)
        self.assertEqual(plan["entities"][0]["name"], "Ardahan")
        self.assertEqual(
            plan["entities"][0]["state_patch"],
            {"appearance": {"outfit": {"tshirt": "red"}}},
        )

    def test_fallback_ordinary_capitalized_words_never_become_entities(self):
        from agent_app.film_planner import build_fallback_plan

        for message in (
            "The red shirt",
            "Bright red shirt",
            "The phone is on",
        ):
            with self.subTest(message=message):
                plan = build_fallback_plan(message, {"entities": []}, None)
                body = {
                    key: value for key, value in plan.items() if key != "suggestions"
                }
                self.assertEqual(body, empty_plan())
                self.assertEqual(plan.get("suggestions"), [])
                names = [entity["name"] for entity in plan["entities"]]
                self.assertNotIn("The", names)
                self.assertNotIn("Bright", names)

    def test_fallback_explicit_character_creation_applies_colour_and_phone(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "Karakter Arda kırmızı tişört giyiyor, telefonu açıyor",
            {"entities": []},
            None,
        )
        self.assertEqual(len(plan["entities"]), 1)
        self.assertEqual(plan["entities"][0]["name"], "Arda")
        self.assertEqual(
            plan["entities"][0]["state_patch"],
            {
                "appearance": {"outfit": {"tshirt": "red"}},
                "props": {"phone_01": {"state": "on"}},
            },
        )

    def test_fallback_name_only_creation_requires_explicit_character_context(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan("Karakter Arda", {"entities": []}, None)
        self.assertEqual(
            plan["entities"],
            [{"name": "Arda", "kind": "character", "state_patch": {}}],
        )

    def test_fallback_suggests_a_candidate_name_without_creating_an_entity(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "Arda bahçede duruyor", {"entities": []}, None
        )

        self.assertEqual(plan["entities"], [])
        self.assertEqual(
            plan["suggestions"],
            [
                {
                    "name": "Arda",
                    "kind": "character",
                    "label": "Arda karakterini sahneye ekle",
                }
            ],
        )

    def test_fallback_does_not_suggest_stopwords_colors_or_existing_entities(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "The Bright ışık Kırmızı tişört Arda",
            self._snapshot_with("Arda"),
            None,
        )

        self.assertEqual(plan["suggestions"], [])

    def test_fallback_does_not_suggest_a_character_context_word_as_a_name(self):
        from agent_app.film_planner import build_fallback_plan

        # "Karakter" is the Turkish word for "character", not a person's name.
        # Offering it would let the user create a canonical entity literally
        # called "Karakter", which is exactly what the advisory channel is
        # meant to prevent.
        cases = (
            ("Karakter Arda kırmızı tişört giyiyor", ["Arda"]),
            ("Character Elif masada oturuyor", ["Elif"]),
            ("Kisi Zeynep kapıyı kapatıyor", ["Zeynep"]),
            ("Kişi Zeynep kapıyı kapatıyor", ["Zeynep"]),
            ("Oyuncu Can sahneye çıkıyor", ["Can"]),
            ("Actor Deniz yüzüyor", ["Deniz"]),
            ("Person Ada parkta yürüyor", ["Ada"]),
        )
        for message, expected_names in cases:
            with self.subTest(message=message):
                plan = build_fallback_plan(message, {"entities": []}, None)
                names = [
                    suggestion["name"] for suggestion in plan["suggestions"]
                ]
                self.assertEqual(names, expected_names)

    def test_character_context_words_drive_the_regex_and_the_suggestion_stoplist(self):
        from agent_app.film_planner import (
            _CHARACTER_CONTEXT_RE,
            _CHARACTER_CONTEXT_WORDS,
            build_fallback_suggestions,
        )

        # The context regex and the suggestion stoplist must agree on the
        # vocabulary; otherwise a context word can drift into being offered
        # as a character name.
        alternation = (
            _CHARACTER_CONTEXT_RE.pattern.split("(?i:", 1)[1].split(")", 1)[0]
        )
        self.assertEqual(tuple(alternation.split("|")), _CHARACTER_CONTEXT_WORDS)

        for word in _CHARACTER_CONTEXT_WORDS:
            with self.subTest(word=word):
                self.assertIsNotNone(
                    _CHARACTER_CONTEXT_RE.search("%s Arda" % word.title())
                )
                names = [
                    suggestion["name"]
                    for suggestion in build_fallback_suggestions(
                        "%s Arda" % word.title(), {"entities": []}
                    )
                ]
                self.assertNotIn(word.title(), names)
                self.assertEqual(names, ["Arda"])

    def test_fallback_suggestions_are_capped_at_three(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "Arda Bora Cem Deniz Ege", {"entities": []}, None
        )

        self.assertEqual(
            [suggestion["name"] for suggestion in plan["suggestions"]],
            ["Arda", "Bora", "Cem"],
        )

    def test_fallback_suggestions_are_empty_for_a_message_without_candidates(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan("telefonu açık", {"entities": []}, None)

        self.assertEqual(plan["suggestions"], [])

    # --- Step 1: Deterministic fallback regression tests ---

    def test_fallback_scene_description_creates_playable_motion_plan(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "bir bakkalcinin filmini yap seneryoyu sen oluştur",
            {"entities": []},
            None,
            source="prompt",
        )

        self.assertEqual(
            plan["entities"],
            [{"name": "Ana Karakter", "kind": "character", "state_patch": {}}],
        )
        self.assertTrue(plan["scene_updates"]["environment"])
        self.assertTrue(plan["scene_updates"]["camera"])
        self.assertEqual(len(plan["timeline_actions"]), 2)
        for action in plan["timeline_actions"]:
            self.assertEqual(action["action"], "run")
            self.assertEqual(action["target"], "Ana Karakter")
            self.assertEqual(action["params"], {})
        self.assertEqual(plan["timeline_actions"][0]["time"], 0.0)
        self.assertEqual(plan["timeline_actions"][1]["time"], 6.0)

    def test_fallback_scene_description_does_not_create_neutral_entity_for_edit(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "bir bakkalcinin filmini yap seneryoyu sen oluştur",
            {"entities": []},
            None,
            source="edit",
        )

        self.assertEqual(plan["entities"], [])
        self.assertEqual(plan["timeline_actions"], [])

    def test_fallback_scene_description_reuses_matching_continuity_character(self):
        from agent_app.film_planner import build_fallback_plan

        snapshot = {
            "entities": [
                {"id": "entity-1", "name": "Arda", "kind": "character", "state": {}},
            ]
        }
        plan = build_fallback_plan(
            "Arda için film sahnesi oluştur",
            snapshot,
            None,
            source="prompt",
        )

        self.assertEqual(len(plan["entities"]), 1)
        self.assertEqual(plan["entities"][0]["name"], "Arda")

    def test_fallback_scene_description_uses_explicit_character_name(self):
        from agent_app.film_planner import build_fallback_plan

        plan = build_fallback_plan(
            "Karakter Elif için film sahnesi oluştur",
            {"entities": []},
            None,
            source="prompt",
        )

        self.assertEqual(len(plan["entities"]), 1)
        self.assertEqual(plan["entities"][0]["name"], "Elif")

    def test_fallback_scene_description_keeps_two_keyframes_inside_short_timeline(self):
        from agent_app.film_planner import build_fallback_plan
        from unittest.mock import MagicMock

        # Create a mock shot with a short timeline duration (0.2 seconds)
        shot = MagicMock()
        shot.scene = MagicMock()
        shot.scene.settings = {"timeline": {"duration": 0.2}}

        plan = build_fallback_plan(
            "bir bakkalcinin filmini yap seneryoyu sen oluştur",
            {"entities": []},
            shot,
            source="prompt",
        )

        self.assertEqual(len(plan["timeline_actions"]), 2)
        t0 = plan["timeline_actions"][0]["time"]
        t1 = plan["timeline_actions"][1]["time"]
        self.assertNotEqual(t0, t1)
        self.assertTrue(0.0 <= t0 <= 0.2)
        self.assertTrue(0.0 <= t1 <= 0.2)
        # The later time should be at 60% of 0.2 = 0.12
        self.assertAlmostEqual(max(t0, t1), 0.12, places=5)

    def test_a_configured_planner_also_gets_advisory_suggestions(self):
        from agent_app.film_planner import build_plan_or_fallback

        def planner(**kwargs):
            return empty_plan()

        with override_settings(FILM_PLANNER=planner):
            plan = build_plan_or_fallback(
                message="Arda bahçede duruyor",
                snapshot={"entities": []},
                shot=None,
                user=None,
            )

        self.assertEqual(plan["entities"], [])
        self.assertEqual(
            plan["suggestions"],
            [
                {
                    "name": "Arda",
                    "kind": "character",
                    "label": "Arda karakterini sahneye ekle",
                }
            ],
        )

    @override_settings(FILM_PLANNER=None)
    def test_build_plan_or_fallback_defaults_to_deterministic_offline_plan(self):
        from agent_app.film_planner import build_plan_or_fallback

        first = build_plan_or_fallback(
            message="Karakter Arda",
            snapshot={"entities": []},
            shot=None,
            user=None,
        )
        second = build_plan_or_fallback(
            message="Karakter Arda",
            snapshot={"entities": []},
            shot=None,
            user=None,
        )

        expected = {
            "entities": [
                {"name": "Arda", "kind": "character", "state_patch": {}}
            ],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
            # "Karakter" is the context word, not a name: it is never offered
            # as a character.  The whole plan is still pinned exactly.
            "suggestions": [
                {
                    "name": "Arda",
                    "kind": "character",
                    "label": "Arda karakterini sahneye ekle",
                },
            ],
        }
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)

    def test_build_plan_or_fallback_validates_configured_planner_output(self):
        from agent_app.film_planner import build_plan_or_fallback

        def valid_planner(**kwargs):
            return empty_plan()

        def free_form_planner(**kwargs):
            return "make Arda taller"

        def failing_planner(**kwargs):
            raise RuntimeError("planner unavailable")

        with override_settings(FILM_PLANNER=valid_planner):
            result = build_plan_or_fallback(
                message="Arda",
                snapshot={"entities": []},
                shot=None,
                user=None,
            )
        body = {key: value for key, value in result.items() if key != "suggestions"}
        self.assertEqual(body, empty_plan())
        self.assertEqual(
            result["suggestions"],
            [
                {
                    "name": "Arda",
                    "kind": "character",
                    "label": "Arda karakterini sahneye ekle",
                }
            ],
        )
        for configured in (free_form_planner, failing_planner, "not-callable"):
            with self.subTest(configured=configured):
                with override_settings(FILM_PLANNER=configured):
                    with self.assertRaises(ValueError):
                        build_plan_or_fallback(
                            message="Arda",
                            snapshot={"entities": []},
                            shot=None,
                            user=None,
                        )


    def test_build_plan_or_fallback_forwards_normalized_attachment_ids(self):
        from agent_app.film_planner import build_plan_or_fallback

        captured = {}

        def planner(**kwargs):
            captured.update(kwargs)
            return empty_plan()

        asset_id = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
        with override_settings(FILM_PLANNER=planner):
            result = build_plan_or_fallback(
                message="Arda",
                snapshot={"entities": []},
                shot=None,
                user=None,
                attachment_asset_ids=[asset_id.upper()],
            )

        body = {key: value for key, value in result.items() if key != "suggestions"}
        self.assertEqual(body, empty_plan())
        self.assertEqual(
            result.get("suggestions"),
            [
                {
                    "name": "Arda",
                    "kind": "character",
                    "label": "Arda karakterini sahneye ekle",
                }
            ],
        )
        self.assertEqual(captured.get("attachment_asset_ids"), [asset_id])

    def test_build_plan_or_fallback_keeps_legacy_planners_working(self):
        from agent_app.film_planner import build_plan_or_fallback

        seen = {}

        def legacy_planner(message, snapshot, shot, user):
            seen["message"] = message
            return empty_plan()

        with override_settings(FILM_PLANNER=legacy_planner):
            result = build_plan_or_fallback(
                message="Arda",
                snapshot={"entities": []},
                shot=None,
                user=None,
                attachment_asset_ids=["3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"],
            )

        body = {key: value for key, value in result.items() if key != "suggestions"}
        self.assertEqual(body, empty_plan())
        self.assertEqual(
            result.get("suggestions"),
            [
                {
                    "name": "Arda",
                    "kind": "character",
                    "label": "Arda karakterini sahneye ekle",
                }
            ],
        )
        self.assertEqual(seen["message"], "Arda")

    def test_build_plan_or_fallback_rejects_unvalidated_attachment_ids(self):
        from agent_app.film_planner import build_plan_or_fallback

        def planner(**kwargs):  # pragma: no cover - must never be reached
            raise AssertionError("planner must not be called")

        invalid_values = (
            "not-a-list",
            [7],
            [{"asset_id": "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"}],
            ["https://example.com/a.glb"],
            ["not-a-uuid"],
        )
        for invalid in invalid_values:
            with self.subTest(invalid=invalid):
                with override_settings(FILM_PLANNER=planner):
                    with self.assertRaises(ValueError):
                        build_plan_or_fallback(
                            message="Arda",
                            snapshot={"entities": []},
                            shot=None,
                            user=None,
                            attachment_asset_ids=invalid,
                        )


class FilmPlannerApplyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="planner@example.com", username="planner")
        self.other = User.objects.create(email="planner-other@example.com", username="planner-other")
        self.project = FilmProject.objects.create(user=self.user, title="Film")
        self.sequence = FilmSequence.objects.create(
            project=self.project, name="Sequence", order=1
        )
        self.scene1 = Scene.objects.create(
            user=self.user,
            name="Shot one",
            settings={"timeline": {"fps": 24, "duration": 4}},
        )
        self.scene2 = Scene.objects.create(user=self.user, name="Shot two")
        self.shot1 = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=self.scene1,
            order=1,
            title="Shot 1",
        )
        self.shot2 = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=self.scene2,
            order=2,
            title="Shot 2",
        )

    def test_generic_scene_fallback_has_interpolated_character_motion(self):
        from agent_app import entity_system
        from agent_app.film_planner import apply_plan, build_fallback_plan

        self.scene1.settings = {"timeline": {"fps": 30, "duration": 10}}
        self.scene1.save(update_fields=["settings"])

        plan = build_fallback_plan(
            "bir bakkalcinin filmini yap seneryoyu sen oluştur",
            {"entities": []},
            self.shot1,
            source="prompt",
        )
        result = apply_plan(
            plan, project=self.project, shot=self.shot1, user=self.user
        )

        self.assertEqual(
            WorldEntity.objects.filter(canonical_name="Ana Karakter").count(), 1
        )
        self.assertEqual(WorldEntity.objects.count(), 1)
        self.assertEqual(
            SceneBinding.objects.filter(scene=self.scene1).count(), 1
        )
        self.assertEqual(len(result["timeline"]["keyframes"]), 2)

        node = SceneNode.objects.get(scene=self.scene1)
        at_start = entity_system.timeline_state_at(result["timeline"], 0.0)
        at_mid = entity_system.timeline_state_at(result["timeline"], 3.0)
        start_position = at_start["nodes"][str(node.id)]["transform"]["position"]
        mid_position = at_mid["nodes"][str(node.id)]["transform"]["position"]
        self.assertNotEqual(start_position[0], mid_position[0])

        self.shot1.refresh_from_db()
        self.assertEqual(self.shot1.duration_sec, result["timeline"]["duration"])

    def test_repeated_generic_scene_describe_does_not_accumulate_motion(self):
        from agent_app import entity_system
        from agent_app.film_planner import apply_plan, build_fallback_plan

        self.scene1.settings = {"timeline": {"fps": 30, "duration": 10}}
        self.scene1.save(update_fields=["settings"])
        message = "bir bakkalcinin filmini yap seneryoyu sen oluştur"
        plan = build_fallback_plan(
            message, {"entities": []}, self.shot1, source="prompt"
        )

        first = apply_plan(
            plan, project=self.project, shot=self.shot1, user=self.user,
            message=message,
        )
        first_keyframes = first["timeline"]["keyframes"]
        node = SceneNode.objects.get(scene=self.scene1)
        first_position = list(node.components["transform"]["position"])

        second = apply_plan(
            plan, project=self.project, shot=self.shot1, user=self.user,
            message=message,
        )

        self.assertEqual(len(second["timeline"]["keyframes"]), 2)
        self.assertEqual(
            [keyframe["time"] for keyframe in second["timeline"]["keyframes"]],
            [keyframe["time"] for keyframe in first_keyframes],
        )
        at_start = entity_system.timeline_state_at(second["timeline"], 0.0)
        at_mid = entity_system.timeline_state_at(second["timeline"], 3.0)
        start_x = at_start["nodes"][str(node.id)]["transform"]["position"][0]
        mid_x = at_mid["nodes"][str(node.id)]["transform"]["position"][0]
        self.assertNotEqual(start_x, mid_x)

        node.refresh_from_db()
        self.assertEqual(node.components["transform"]["position"], first_position)

    def test_apply_plan_reuses_entity_across_shots_and_binds_stable_identity(self):
        from agent_app.film_planner import apply_plan

        entity = WorldEntity.objects.create(
            project=self.project,
            canonical_name="Arda",
            kind="character",
            identity_lock=["face"],
            state={"identity": {"face": "original", "name": "Arda"}},
        )
        first = apply_plan(
            entity_plan(
                patch={
                    "identity": {"face": "changed", "name": "Arda"},
                    "appearance": {"outfit": {"tshirt": "red"}},
                }
            ),
            project=self.project,
            shot=self.shot1,
            user=self.user,
        )
        second = apply_plan(
            entity_plan(
                patch={
                    "props": {
                        "phone_01": {
                            "state": "on",
                            "screen": {"text": "Neredesin?"},
                        }
                    }
                }
            ),
            project=self.project,
            shot=self.shot2,
            user=self.user,
            source="edit",
        )

        self.assertEqual(WorldEntity.objects.count(), 1)
        entity.refresh_from_db()
        self.assertEqual(first["updated_entity_ids"], [str(entity.id)])
        self.assertEqual(second["updated_entity_ids"], [str(entity.id)])
        self.assertEqual(entity.state["appearance"]["outfit"]["tshirt"], "red")
        self.assertEqual(entity.state["props"]["phone_01"]["screen"]["text"], "Neredesin?")
        self.assertEqual(entity.identity_lock, ["face"])
        self.assertEqual(entity.state["identity"]["face"], "original")
        self.assertEqual(entity.revisions.count(), 2)
        self.assertEqual(
            set(entity.revisions.values_list("shot_id", flat=True)),
            {self.shot1.id, self.shot2.id},
        )
        self.assertEqual(entity.revisions.get(shot=self.shot1).source, "prompt")
        self.assertEqual(entity.revisions.get(shot=self.shot2).source, "edit")
        for scene in (self.scene1, self.scene2):
            binding = SceneBinding.objects.get(scene=scene, world_entity=entity)
            self.assertEqual(binding.node.scene_id, scene.id)
            self.assertEqual(
                binding.node.components["identity"]["stable_id"], str(entity.id)
            )
            self.assertEqual(binding.world_entity_id, entity.id)
        self.assertEqual(second["notes"], ["offline test"])
        self.shot2.refresh_from_db()
        self.assertEqual(second["continuity"], self.shot2.continuity_snapshot)
        self.assertEqual(
            set(second),
            {
                "scene",
                "timeline",
                "camera",
                "continuity",
                "updated_entity_ids",
                "notes",
                "suggestions",
            },
        )
        self.assertEqual(second["suggestions"], [])

    def test_apply_plan_preserves_identity_locks_and_canonical_revision(self):
        from agent_app.film_planner import apply_plan

        entity = WorldEntity.objects.create(
            project=self.project,
            canonical_name="Arda",
            kind="character",
            identity_lock=["face"],
            state={"identity": {"face": "original", "name": "Arda"}},
        )
        plan = entity_plan(
            patch={
                "identity": {"face": "changed", "name": "Arda"},
                "appearance": {"outfit": {"tshirt": "blue"}},
            }
        )
        plan["entities"][0]["locked_fields"] = []

        result = apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)

        entity.refresh_from_db()
        self.assertEqual(entity.identity_lock, ["face"])
        self.assertEqual(entity.state["identity"]["face"], "original")
        self.assertEqual(entity.state["appearance"]["outfit"]["tshirt"], "blue")
        revision = entity.revisions.get()
        self.assertEqual(revision.patch["identity"], {"name": "Arda"})
        self.assertEqual(revision.actor_user_id, self.user.id)
        self.assertEqual(revision.scene_id, self.scene1.id)
        self.assertEqual(result["updated_entity_ids"], [str(entity.id)])

    def test_invalid_apply_plan_never_mutates_world_scene_or_shot(self):
        from agent_app.film_planner import apply_plan

        original_settings = copy.deepcopy(self.scene1.settings)
        invalid = entity_plan()
        invalid["timeline_actions"] = [
            {"time": 0, "action": "unknown", "target": "Arda", "params": {}}
        ]
        with self.assertRaises(ValueError):
            apply_plan(invalid, project=self.project, shot=self.shot1, user=self.user)

        self.scene1.refresh_from_db()
        self.shot1.refresh_from_db()
        self.assertEqual(self.scene1.settings, original_settings)
        self.assertEqual(self.shot1.continuity_snapshot, {})
        self.assertEqual(WorldEntity.objects.count(), 0)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
        self.assertEqual(SceneNode.objects.count(), 0)
        self.assertEqual(SceneBinding.objects.count(), 0)

    def test_application_error_rolls_back_every_write(self):
        from agent_app.film_planner import apply_plan

        plan = empty_plan()
        plan["scene_updates"] = {"name": "Must roll back"}
        plan["entities"] = [
            {"name": "Arda", "kind": "character", "state_patch": {}},
            {"name": "Leyla", "kind": "character", "state_patch": {}},
        ]
        real_patch = apply_world_entity_patch
        calls = 0

        def fail_second_patch(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("forced patch failure")
            return real_patch(*args, **kwargs)

        with mock.patch(
            "agent_app.film_planner.apply_world_entity_patch",
            side_effect=fail_second_patch,
        ):
            with self.assertRaisesRegex(RuntimeError, "forced patch failure"):
                apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)

        self.scene1.refresh_from_db()
        self.shot1.refresh_from_db()
        self.assertEqual(self.scene1.name, "Shot one")
        self.assertEqual(self.scene1.settings["timeline"]["fps"], 24)
        self.assertEqual(self.shot1.continuity_snapshot, {})
        self.assertEqual(WorldEntity.objects.count(), 0)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
        self.assertEqual(SceneNode.objects.count(), 0)
        self.assertEqual(SceneBinding.objects.count(), 0)

    def test_apply_plan_rejects_ownership_and_broken_project_chain(self):
        from agent_app.film_planner import apply_plan

        foreign_project = FilmProject.objects.create(user=self.other, title="Foreign")
        foreign_sequence = FilmSequence.objects.create(project=foreign_project, name="Foreign")
        foreign_scene = Scene.objects.create(user=self.other, name="Foreign scene")
        foreign_shot = FilmShot.objects.create(
            project=foreign_project,
            sequence=foreign_sequence,
            scene=foreign_scene,
            order=1,
        )
        broken_chain = FilmShot.objects.create(
            project=self.project,
            sequence=foreign_sequence,
            scene=self.scene1,
            order=3,
        )
        cases = [
            (self.project, self.shot1, self.other),
            (foreign_project, self.shot1, self.user),
            (self.project, foreign_shot, self.user),
            (self.project, broken_chain, self.user),
            (foreign_project, foreign_shot, self.user),
        ]
        for project, shot, user in cases:
            with self.subTest(project=project.id, shot=shot.id, user=user.id):
                with self.assertRaises(ValueError):
                    apply_plan(entity_plan(), project=project, shot=shot, user=user)
        self.assertEqual(WorldEntity.objects.count(), 0)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_apply_plan_rejects_foreign_owned_scene(self):
        from agent_app.film_planner import apply_plan

        foreign_scene = Scene.objects.create(user=self.other, name="Foreign")
        self.shot1.scene = foreign_scene
        self.shot1.save(update_fields=["scene"])
        with self.assertRaises(ValueError):
            apply_plan(entity_plan(), project=self.project, shot=self.shot1, user=self.user)
        self.assertEqual(WorldEntity.objects.count(), 0)

    def test_apply_plan_binds_only_same_project_entity_assets(self):
        from agent_app.film_planner import apply_plan

        library = Scene.objects.create(user=self.user, name="Library")
        scene_asset = SceneAsset.objects.create(
            user=self.user, scene=library, name="Arda model", file_type="gltf"
        )
        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )
        asset = WorldAsset.objects.create(
            project=self.project,
            world_entity=entity,
            scene_asset=scene_asset,
            kind="3d_model",
        )
        plan = entity_plan(
            patch={"model": {"primary_asset_id": str(asset.id), "representation": "3d"}}
        )
        apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)
        binding = SceneBinding.objects.get(scene=self.scene1, world_entity=entity)
        self.assertEqual(binding.world_asset_id, asset.id)
        self.assertEqual(binding.node.asset_id, scene_asset.id)

        other_project = FilmProject.objects.create(user=self.user, title="Other")
        foreign_asset = WorldAsset.objects.create(
            project=other_project,
            world_entity=entity,
            scene_asset=scene_asset,
            kind="3d_model",
        )
        bad_plan = entity_plan(patch={"model": {"primary_asset_id": str(foreign_asset.id)}})
        with self.assertRaises(ValueError):
            apply_plan(bad_plan, project=self.project, shot=self.shot2, user=self.user)
        entity.refresh_from_db()
        self.assertEqual(entity.state["model"]["primary_asset_id"], str(asset.id))
        self.assertEqual(entity.revisions.count(), 1)
        self.assertFalse(SceneBinding.objects.filter(scene=self.scene2).exists())

    def test_apply_plan_rejects_malformed_asset_id_without_revision(self):
        from agent_app.film_planner import apply_plan

        WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )
        plan = entity_plan(patch={"model": {"primary_asset_id": "not-a-uuid"}})
        with self.assertRaises(ValueError):
            apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
        self.assertEqual(SceneBinding.objects.count(), 0)

    def test_apply_plan_rejects_malformed_nested_state_without_mutating(self):
        from agent_app.film_planner import apply_plan

        plan = entity_plan(
            patch={
                "animation": {
                    "keyframes": [{"time": 0, "unexpected": True}],
                }
            }
        )
        plan["scene_updates"] = {"name": "Must roll back"}
        with self.assertRaises(ValueError):
            apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)

        self.scene1.refresh_from_db()
        self.shot1.refresh_from_db()
        self.assertEqual(self.scene1.name, "Shot one")
        self.assertEqual(self.shot1.continuity_snapshot, {})
        self.assertEqual(WorldEntity.objects.count(), 0)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
        self.assertEqual(SceneNode.objects.count(), 0)
        self.assertEqual(SceneBinding.objects.count(), 0)

    def test_all_state_asset_reference_fields_enforce_the_same_guards(self):
        from agent_app.film_planner import apply_plan

        original_settings = copy.deepcopy(self.scene1.settings)
        for field, rejection in (
            ("props", "invalid"),
            ("props", "project"),
            ("props", "entity"),
            ("props", "owner"),
            ("render", "invalid"),
            ("render", "project"),
            ("render", "entity"),
            ("render", "owner"),
        ):
            with self.subTest(field=field, rejection=rejection):
                self.scene1.name = "Shot one"
                self.scene1.settings = copy.deepcopy(original_settings)
                self.scene1.save()
                self.shot1.refresh_from_db()
                entity = WorldEntity.objects.create(
                    project=self.project,
                    canonical_name=f"Arda-{field}-{rejection}",
                    kind="character",
                )
                reference = "not-a-uuid"
                if rejection != "invalid":
                    asset_owner = self.other if rejection == "owner" else self.user
                    asset_scene = Scene.objects.create(
                        user=asset_owner, name=f"Library-{field}-{rejection}"
                    )
                    scene_asset = SceneAsset.objects.create(
                        user=asset_owner,
                        scene=asset_scene,
                        name="Reference",
                        file_type="gltf",
                    )
                    asset_project = self.project
                    asset_entity = entity
                    if rejection == "project":
                        asset_project = FilmProject.objects.create(
                            user=self.user, title=f"Other-{field}"
                        )
                    if rejection == "entity":
                        asset_entity = WorldEntity.objects.create(
                            project=self.project,
                            canonical_name=f"Other-{field}",
                            kind="character",
                        )
                    asset = WorldAsset.objects.create(
                        project=asset_project,
                        world_entity=asset_entity,
                        scene_asset=scene_asset,
                        kind="3d_model",
                    )
                    reference = str(asset.id)

                if field == "props":
                    patch = {"props": {"phone_01": {"asset_id": reference}}}
                else:
                    patch = {
                        "render": {"material": {"texture_asset_id": reference}}
                    }
                plan = entity_plan(name=entity.canonical_name, patch=patch)
                plan["scene_updates"] = {"name": "Must roll back"}
                with self.assertRaises(ValueError):
                    apply_plan(
                        plan, project=self.project, shot=self.shot1, user=self.user
                    )

                entity.refresh_from_db()
                self.scene1.refresh_from_db()
                self.shot1.refresh_from_db()
                self.assertEqual(entity.state, {})
                self.assertEqual(entity.revisions.count(), 0)
                self.assertFalse(SceneBinding.objects.filter(world_entity=entity).exists())
                self.assertEqual(self.scene1.name, "Shot one")
                self.assertEqual(self.scene1.settings, original_settings)
                self.assertEqual(self.shot1.continuity_snapshot, {})

    def test_apply_plan_rejects_cross_project_asset_on_existing_binding(self):
        from agent_app.film_planner import apply_plan

        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )
        other_project = FilmProject.objects.create(user=self.user, title="Other")
        foreign_asset = WorldAsset.objects.create(
            project=other_project, world_entity=entity, kind="3d_model"
        )
        node = SceneNode.objects.create(
            scene=self.scene1,
            name="Arda",
            components={
                "identity": {
                    "stable_id": str(entity.id),
                    "world_entity_id": str(entity.id),
                }
            },
        )
        SceneBinding.objects.create(
            scene=self.scene1,
            node=node,
            world_entity=entity,
            world_asset=foreign_asset,
        )
        with self.assertRaises(ValueError):
            apply_plan(empty_plan(), project=self.project, shot=self.shot1, user=self.user)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_empty_plan_rejects_every_existing_binding_identity_mismatch(self):
        from agent_app.film_planner import apply_plan

        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )
        node = SceneNode.objects.create(scene=self.scene1, name="Arda")
        SceneBinding.objects.create(
            scene=self.scene1, node=node, world_entity=entity
        )
        original_settings = copy.deepcopy(self.scene1.settings)
        valid_identity = {
            "stable_id": str(entity.id),
            "world_entity_id": str(entity.id),
        }
        for identity in (
            {**valid_identity, "stable_id": "somebody-else"},
            {**valid_identity, "world_entity_id": "somebody-else"},
            {},
        ):
            with self.subTest(identity=identity):
                node.components = {"identity": identity}
                node.save(update_fields=["components"])
                self.scene1.name = "Shot one"
                self.scene1.settings = copy.deepcopy(original_settings)
                self.scene1.save()
                with self.assertRaises(ValueError):
                    apply_plan(
                        empty_plan(),
                        project=self.project,
                        shot=self.shot1,
                        user=self.user,
                    )
                self.scene1.refresh_from_db()
                self.shot1.refresh_from_db()
                self.assertEqual(self.scene1.name, "Shot one")
                self.assertEqual(self.scene1.settings, original_settings)
                self.assertEqual(self.shot1.continuity_snapshot, {})
                self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_empty_plan_rejects_invalid_existing_node_asset_relationships(self):
        from agent_app.film_planner import apply_plan

        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )
        other_entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Leyla", kind="character"
        )
        other_project = FilmProject.objects.create(user=self.user, title="Other")
        original_settings = copy.deepcopy(self.scene1.settings)
        for rejection in ("owner", "project", "entity", "unbound"):
            with self.subTest(rejection=rejection):
                self.scene1.name = "Shot one"
                self.scene1.settings = copy.deepcopy(original_settings)
                self.scene1.save()
                owner = self.other if rejection == "owner" else self.user
                asset_scene = Scene.objects.create(user=owner, name="Asset library")
                scene_asset = SceneAsset.objects.create(
                    user=owner, scene=asset_scene, name="Node asset"
                )
                node = SceneNode.objects.create(
                    scene=self.scene1,
                    name="Arda",
                    asset=scene_asset,
                    components={
                        "identity": {
                            "stable_id": str(entity.id),
                            "world_entity_id": str(entity.id),
                        }
                    },
                )
                SceneBinding.objects.create(
                    scene=self.scene1, node=node, world_entity=entity
                )
                if rejection != "unbound":
                    WorldAsset.objects.create(
                        project=other_project if rejection == "project" else self.project,
                        world_entity=other_entity if rejection == "entity" else entity,
                        scene_asset=scene_asset,
                        kind="3d_model",
                    )
                with self.assertRaises(ValueError):
                    apply_plan(
                        empty_plan(),
                        project=self.project,
                        shot=self.shot1,
                        user=self.user,
                    )
                self.scene1.refresh_from_db()
                self.shot1.refresh_from_db()
                self.assertEqual(self.scene1.name, "Shot one")
                self.assertEqual(self.scene1.settings, original_settings)
                self.assertEqual(self.shot1.continuity_snapshot, {})
                self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
                node.delete()

    def test_timeline_actions_use_supported_handler_and_normalized_timeline(self):
        from agent_app.film_planner import apply_plan

        self.scene1.settings = {
            "timeline": {
                "fps": 0,
                "duration": 2,
                "keyframes": [{"time": 1, "node_id": "existing"}],
            }
        }
        self.scene1.save(update_fields=["settings"])
        plan = entity_plan(camera={"position": [3, 2, 4], "fov": 50})
        plan["timeline_actions"] = [
            {"time": 99, "action": "wave", "target": "Arda", "params": {}}
        ]

        result = apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)

        self.scene1.refresh_from_db()
        entity = WorldEntity.objects.get()
        node = SceneNode.objects.get(scene=self.scene1)
        self.assertEqual(result["timeline"]["fps"], 30)
        self.assertEqual(result["timeline"]["duration"], 2.0)
        self.assertEqual(
            [keyframe["time"] for keyframe in result["timeline"]["keyframes"]],
            [1.0, 2.0],
        )
        action_keyframe = result["timeline"]["keyframes"][-1]
        self.assertEqual(action_keyframe["action"], "wave")
        self.assertEqual(action_keyframe["node_id"], str(node.id))
        self.assertEqual(node.components["animation"]["active_action"], "wave")
        self.assertEqual(node.components["identity"]["stable_id"], str(entity.id))
        self.assertEqual(result["scene"]["settings"]["timeline"], result["timeline"])
        self.assertEqual(result["camera"]["position"], [3, 2, 4])
        self.assertEqual(result["camera"]["fov"], 50)

    def test_unknown_timeline_target_rolls_back_entity_and_revision(self):
        from agent_app.film_planner import apply_plan

        plan = entity_plan()
        plan["timeline_actions"] = [
            {"time": 0, "action": "wave", "target": "Nobody", "params": {}}
        ]
        with self.assertRaises(ValueError):
            apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)
        self.assertEqual(WorldEntity.objects.count(), 0)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
        self.assertEqual(SceneNode.objects.count(), 0)

    def test_continuity_carries_prior_relevant_entities_into_subset_edit(self):
        from agent_app.film_planner import apply_plan

        first_plan = empty_plan()
        first_plan["entities"] = [
            {
                "name": "Arda",
                "kind": "character",
                "state_patch": {"appearance": {"outfit": {"tshirt": "red"}}},
            },
            {
                "name": "Leyla",
                "kind": "character",
                "state_patch": {"appearance": {"outfit": {"tshirt": "green"}}},
            },
        ]
        first = apply_plan(
            first_plan, project=self.project, shot=self.shot1, user=self.user
        )
        self.assertEqual(
            {entity["name"] for entity in first["continuity"]["entities"]},
            {"Arda", "Leyla"},
        )

        second = apply_plan(
            entity_plan(
                name="Arda",
                patch={"appearance": {"outfit": {"tshirt": "blue"}}},
            ),
            project=self.project,
            shot=self.shot2,
            user=self.user,
        )

        arda = WorldEntity.objects.get(canonical_name="Arda")
        leyla = WorldEntity.objects.get(canonical_name="Leyla")
        self.assertEqual(second["updated_entity_ids"], [str(arda.id)])
        self.assertEqual(
            {entity["name"] for entity in second["continuity"]["entities"]},
            {"Arda", "Leyla"},
        )
        self.assertLessEqual(
            len(second["continuity"]["entities"]), MAX_ENTITY_SNAPSHOTS
        )
        self.assertLessEqual(len(second["continuity"]["recent_shots"]), 5)
        self.assertEqual(leyla.revisions.count(), 1)

    def test_continuity_snapshot_is_bounded_and_persisted(self):
        from agent_app.film_planner import apply_plan

        for index in range(MAX_ENTITY_SNAPSHOTS + 5):
            WorldEntity.objects.create(
                project=self.project,
                canonical_name=f"Entity {index:02d}",
                kind="prop",
            )
        for index in range(3, 9):
            FilmShot.objects.create(
                project=self.project,
                sequence=self.sequence,
                scene=self.scene1,
                order=index,
                title=f"Shot {index}",
            )
        future = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=self.scene1,
            order=9,
            title="Future",
        )

        result = apply_plan(empty_plan(), project=self.project, shot=self.shot2, user=self.user)

        self.shot2.refresh_from_db()
        continuity = result["continuity"]
        self.assertEqual(continuity, self.shot2.continuity_snapshot)
        self.assertEqual(continuity["last_n_shots"], 5)
        self.assertLessEqual(len(continuity["entities"]), MAX_ENTITY_SNAPSHOTS)
        self.assertLessEqual(len(continuity["recent_shots"]), 5)
        self.assertNotIn(str(future.id), [shot["id"] for shot in continuity["recent_shots"]])

    def test_apply_plan_creates_real_owned_scene_for_sceneless_shot(self):
        from agent_app.film_planner import apply_plan

        self.shot1.scene = None
        self.shot1.save(update_fields=["scene"])
        result = apply_plan(empty_plan(), project=self.project, shot=self.shot1, user=self.user)

        self.shot1.refresh_from_db()
        self.assertIsNotNone(self.shot1.scene_id)
        self.assertEqual(self.shot1.scene.user_id, self.user.id)
        self.assertEqual(result["scene"]["id"], str(self.shot1.scene_id))
        self.assertEqual(result["scene"]["nodes"], [])
        self.assertIn("tracks", result["timeline"])

    def test_generic_scene_fallback_has_interpolated_character_motion(self):
        from agent_app.film_planner import apply_plan, build_fallback_plan
        from agent_app import entity_system

        # Build the fallback plan for the reported sentence with the test shot's ten-second scene timeline
        plan = build_fallback_plan(
            "bir bakkalcinin filmini yap seneryoyu sen oluştur",
            {"entities": []},
            self.shot1,
            source="prompt",
        )

        # Apply it with apply_plan
        result = apply_plan(plan, project=self.project, shot=self.shot1, user=self.user)

        # Assert one canonical WorldEntity named Ana Karakter, one SceneBinding, and two timeline keyframes exist
        self.assertEqual(WorldEntity.objects.count(), 1)
        entity = WorldEntity.objects.get()
        self.assertEqual(entity.canonical_name, "Ana Karakter")
        self.assertEqual(SceneBinding.objects.count(), 1)
        self.assertEqual(len(result["timeline"]["keyframes"]), 2)

        # Call entity_system.timeline_state_at at time 0.0 and 3.0
        state_at_0 = entity_system.timeline_state_at(result["timeline"], 0.0)
        state_at_3 = entity_system.timeline_state_at(result["timeline"], 3.0)

        # Assert the node's interpolated transform.position[0] differs between the two samples
        node_id = str(result["scene"]["nodes"][0]["id"])
        pos_0 = state_at_0["nodes"][node_id]["transform"]["position"][0]
        pos_3 = state_at_3["nodes"][node_id]["transform"]["position"][0]
        self.assertNotEqual(pos_0, pos_3)

        # Assert shot.duration_sec is synchronized with timeline duration
        self.shot1.refresh_from_db()
        self.assertEqual(self.shot1.duration_sec, result["timeline"]["duration"])


class FilmLLMPlannerTests(SimpleTestCase):
    """Tests for the strict built-in LLM planner adapter."""

    @staticmethod
    def _snapshot_with(*names):
        """A bounded continuity snapshot holding the given canonical names."""
        return {
            "entities": [
                {"id": f"entity-{index}", "name": name, "state": {}}
                for index, name in enumerate(names)
            ]
        }

    def _make_mock_response(self, content: str):
        """Create a fake response object with choices[0].message.content."""
        choice = mock.MagicMock()
        choice.message.content = content
        response = mock.MagicMock()
        response.choices = [choice]
        return response

    @override_settings(FILM_LLM_ENABLED=False)
    def test_valid_llm_plan_is_validated_and_returned(self):
        from agent_app.film_planner_llm import build_llm_plan

        # A valid plan with one character, environment/camera updates, and two run actions
        valid_plan = {
            "entities": [
                {
                    "name": "Arda",
                    "kind": "character",
                    "state_patch": {},
                    "locked_fields": [],
                }
            ],
            "scene_updates": {
                "name": "Test Scene",
                "environment": {"preset": "indoor", "background": [0.1, 0.1, 0.15, 1.0], "ambient_intensity": 0.8},
                "camera": {"position": [3.0, 2.0, 4.0], "target": [0.0, 1.0, 0.0], "fov": 50.0, "near": 0.01, "far": 2000.0},
            },
            "timeline_actions": [
                {"time": 0.0, "action": "run", "target": "Arda", "params": {}},
                {"time": 6.0, "action": "run", "target": "Arda", "params": {}},
            ],
            "notes": ["LLM generated"],
        }

        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(valid_plan))
            result = build_llm_plan(
                message="Arda runs in the scene",
                snapshot=self._snapshot_with("Arda"),
                source="prompt",
            )

        self.assertIsNotNone(result)
        self.assertEqual(result["entities"][0]["name"], "Arda")
        self.assertEqual(len(result["timeline_actions"]), 2)
        self.assertEqual(result["timeline_actions"][0]["action"], "run")
        self.assertEqual(result["timeline_actions"][1]["action"], "run")

    @override_settings(FILM_LLM_ENABLED=False)
    def test_llm_json_code_fence_is_extracted(self):
        from agent_app.film_planner_llm import _extract_json

        # Single fenced JSON object
        fenced = '```json\n{"entities": [], "scene_updates": {}, "timeline_actions": [], "notes": []}\n```'
        extracted = _extract_json(fenced)
        self.assertEqual(extracted, {"entities": [], "scene_updates": {}, "timeline_actions": [], "notes": []})

        # Fenced without language tag
        fenced_no_lang = '```\n{"entities": [], "scene_updates": {}, "timeline_actions": [], "notes": []}\n```'
        extracted = _extract_json(fenced_no_lang)
        self.assertEqual(extracted, {"entities": [], "scene_updates": {}, "timeline_actions": [], "notes": []})

        # Prose without JSON object should raise
        with self.assertRaises(ValueError):
            _extract_json("Here is some text without JSON")

        # Multiple JSON objects should raise
        with self.assertRaises(ValueError):
            _extract_json('{"a": 1} {"b": 2}')

        # Nested JSON object (Film plan with state_patch and environment)
        nested_plan = {
            "entities": [
                {
                    "name": "Arda",
                    "kind": "character",
                    "state_patch": {
                        "appearance": {"outfit": {"tshirt": "red"}},
                        "transform": {"position": [1, 2, 3]},
                    },
                    "locked_fields": [],
                }
            ],
            "scene_updates": {
                "environment": {"preset": "indoor", "background": [0.1, 0.1, 0.15, 1.0], "ambient_intensity": 0.8},
                "camera": {"position": [3.0, 2.0, 4.0], "target": [0.0, 1.0, 0.0], "fov": 50.0, "near": 0.01, "far": 2000.0},
            },
            "timeline_actions": [
                {"time": 0.0, "action": "run", "target": "Arda", "params": {}},
                {"time": 6.0, "action": "run", "target": "Arda", "params": {}},
            ],
            "notes": ["LLM generated"],
        }
        fenced_nested = f'```json\n{json.dumps(nested_plan)}\n```'
        extracted = _extract_json(fenced_nested)
        self.assertEqual(extracted, nested_plan)

        # Bare nested JSON object (no fence)
        bare_nested = json.dumps(nested_plan)
        extracted = _extract_json(bare_nested)
        self.assertEqual(extracted, nested_plan)

        # JSON with braces inside string values should not break extraction
        plan_with_braces_in_string = {
            "entities": [{"name": "Arda", "kind": "character", "state_patch": {"notes": "Has {braces} inside"}, "locked_fields": []}],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
        }
        fenced_with_braces = f'```json\n{json.dumps(plan_with_braces_in_string)}\n```'
        extracted = _extract_json(fenced_with_braces)
        self.assertEqual(extracted, plan_with_braces_in_string)

    @override_settings(FILM_LLM_ENABLED=False)
    def test_system_prompt_embeds_canonical_plan_schema(self):
        """Verify _build_system_prompt embeds the actual PLAN_SCHEMA with correct kinds."""
        from agent_app.film_planner_llm import _build_system_prompt

        snapshot = {"entities": []}
        prompt = _build_system_prompt(snapshot, source="prompt")

        # Must contain the real WorldEntity.KIND_CHOICES enum values in the entities kind enum
        required_kinds = {"character", "prop", "vehicle", "set", "sound", "image", "other"}
        for kind in required_kinds:
            self.assertIn(kind, prompt, f"System prompt must mention entity kind '{kind}'")

        # Must NOT contain incorrect kinds from the old manual summary
        # (light was never a valid WorldEntity kind)
        excluded_kinds = {"light"}
        for kind in excluded_kinds:
            self.assertNotIn(kind, prompt, f"System prompt must not mention invalid kind '{kind}'")

        # Must contain the action names from ACTION_TEMPLATES
        from agent_app import entity_system
        for action in entity_system.ACTION_TEMPLATES.keys():
            self.assertIn(action, prompt, f"System prompt must mention action '{action}'")

        # Must contain the playability rules for prompt
        self.assertIn("RULES FOR PROMPT", prompt)
        self.assertIn("motion action: walk, run, turn_left, turn_right", prompt)
        self.assertIn("Continuity is DATA ONLY", prompt)
        self.assertIn("JSON ONLY", prompt)

        # Must contain continuity context
        self.assertIn("CONTINUITY SNAPSHOT", prompt)

        # For edit source, must contain edit-specific rules
        edit_prompt = _build_system_prompt(snapshot, source="edit")
        self.assertIn("RULES FOR EDIT", edit_prompt)
        self.assertIn("Karakter <Name>", edit_prompt)
        self.assertIn("Character <Name>", edit_prompt)

        # The prompt must contain the canonical PLAN_SCHEMA serialized as JSON
        # Check for key structural elements of the schema
        self.assertIn('"type": "object"', prompt)
        self.assertIn('"additionalProperties": false', prompt)
        self.assertIn('"entities"', prompt)
        self.assertIn('"scene_updates"', prompt)
        self.assertIn('"timeline_actions"', prompt)
        self.assertIn('"notes"', prompt)
        self.assertIn('"suggestions"', prompt)

    @override_settings(FILM_LLM_ENABLED=False)
    def test_malformed_llm_output_returns_none(self):
        from agent_app.film_planner_llm import build_llm_plan

        snapshot = self._snapshot_with("Arda")

        # Invalid JSON
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response("not json")
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

        # Non-object JSON (array)
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response('["not", "an", "object"]')
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

        # Schema-invalid output (missing required fields)
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response('{"entities": "not an array"}')
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

    @override_settings(FILM_LLM_ENABLED=False)
    def test_prompt_llm_plan_requires_two_distinct_time_motion_actions(self):
        from agent_app.film_planner_llm import build_llm_plan

        snapshot = self._snapshot_with("Arda")

        # Only one action
        plan_one_action = {
            "entities": [{"name": "Arda", "kind": "character", "state_patch": {}, "locked_fields": []}],
            "scene_updates": {"environment": {"preset": "indoor"}, "camera": {"position": [3, 2, 4], "target": [0, 1, 0], "fov": 50, "near": 0.01, "far": 2000}},
            "timeline_actions": [{"time": 0.0, "action": "run", "target": "Arda", "params": {}}],
            "notes": [],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(plan_one_action))
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

        # Two actions at the same time
        plan_same_time = {
            **plan_one_action,
            "timeline_actions": [
                {"time": 0.0, "action": "run", "target": "Arda", "params": {}},
                {"time": 0.0, "action": "walk", "target": "Arda", "params": {}},
            ],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(plan_same_time))
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

        # Non-motion action only
        plan_no_motion = {
            **plan_one_action,
            "timeline_actions": [
                {"time": 0.0, "action": "wave", "target": "Arda", "params": {}},
                {"time": 6.0, "action": "idle", "target": "Arda", "params": {}},
            ],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(plan_no_motion))
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

        # One motion action plus one non-motion action still lacks translation
        plan_single_motion = {
            **plan_one_action,
            "timeline_actions": [
                {"time": 0.0, "action": "run", "target": "Arda", "params": {}},
                {"time": 6.0, "action": "idle", "target": "Arda", "params": {}},
            ],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(plan_single_motion))
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

        # Action targeting entity not created by the plan
        plan_wrong_target = {
            **plan_one_action,
            "timeline_actions": [
                {"time": 0.0, "action": "run", "target": "Arda", "params": {}},
                {"time": 6.0, "action": "run", "target": "NonExistent", "params": {}},
            ],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(plan_wrong_target))
            result = build_llm_plan(message="test", snapshot=snapshot, source="prompt")
            self.assertIsNone(result)

    @override_settings(FILM_LLM_ENABLED=False)
    def test_edit_llm_plan_rejects_invented_entity_names(self):
        from agent_app.film_planner_llm import build_llm_plan

        # Continuity contains only Arda
        snapshot = self._snapshot_with("Arda")

        # Edit plan naming Bakkal when continuity has only Arda and no explicit Karakter Bakkal context
        edit_plan = {
            "entities": [
                {"name": "Bakkal", "kind": "character", "state_patch": {}, "locked_fields": []}
            ],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": ["Edit plan"],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(edit_plan))
            result = build_llm_plan(message="make Bakkal taller", snapshot=snapshot, source="edit")
            self.assertIsNone(result)

    @override_settings(FILM_LLM_ENABLED=False)
    def test_edit_llm_plan_accepts_existing_or_explicit_entity(self):
        from agent_app.film_planner_llm import build_llm_plan

        # Continuity contains Arda
        snapshot = self._snapshot_with("Arda")

        # Accept exact canonical name from continuity
        edit_plan_1 = {
            "entities": [
                {"name": "Arda", "kind": "character", "state_patch": {"appearance": {"outfit": {"tshirt": "blue"}}}, "locked_fields": []}
            ],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": ["Edit plan"],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(edit_plan_1))
            result = build_llm_plan(message="make Arda wear blue", snapshot=snapshot, source="edit")
            self.assertIsNotNone(result)
            self.assertEqual(result["entities"][0]["name"], "Arda")

        # Accept explicit Karakter Elif name
        edit_plan_2 = {
            "entities": [
                {"name": "Elif", "kind": "character", "state_patch": {}, "locked_fields": []}
            ],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": ["Edit plan"],
        }
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(edit_plan_2))
            result = build_llm_plan(message="Karakter Elif enters the scene", snapshot=snapshot, source="edit")
            self.assertIsNotNone(result)
            self.assertEqual(result["entities"][0]["name"], "Elif")


class FilmPlannerIntegrationTests(SimpleTestCase):
    """Integration tests for build_plan_or_fallback with LLM and fallback."""

    @staticmethod
    def _snapshot_with(*names):
        return {
            "entities": [
                {"id": f"entity-{index}", "name": name, "state": {}}
                for index, name in enumerate(names)
            ]
        }

    def _make_mock_response(self, content: str):
        choice = mock.MagicMock()
        choice.message.content = content
        response = mock.MagicMock()
        response.choices = [choice]
        return response

    @override_settings(
        FILM_LLM_ENABLED=True,
        FILM_LLM_MODEL="test-model",
        OMNIROUTE={"API_KEY": "test-key"},
        FILM_PLANNER=None,
    )
    def test_build_plan_or_fallback_uses_valid_built_in_llm_plan(self):
        from agent_app.film_planner import build_plan_or_fallback

        # Valid LLM plan with character, scene updates, two motion actions
        llm_plan = {
            "entities": [
                {"name": "Arda", "kind": "character", "state_patch": {}, "locked_fields": []}
            ],
            "scene_updates": {
                "environment": {"preset": "indoor"},
                "camera": {"position": [3, 2, 4], "target": [0, 1, 0], "fov": 50, "near": 0.01, "far": 2000},
            },
            "timeline_actions": [
                {"time": 0.0, "action": "run", "target": "Arda", "params": {}},
                {"time": 6.0, "action": "run", "target": "Arda", "params": {}},
            ],
            "notes": ["LLM plan"],
        }

        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(llm_plan))
            result = build_plan_or_fallback(
                message="bir bakkalcinin filmini yap seneryoyu sen oluştur",
                snapshot=self._snapshot_with(),
                shot=mock.MagicMock(),
                user=None,
                source="prompt",
            )

        # Should return the LLM plan, not the deterministic fallback
        self.assertEqual(result["entities"][0]["name"], "Arda")
        self.assertEqual(len(result["timeline_actions"]), 2)
        self.assertEqual(result["timeline_actions"][0]["action"], "run")
        self.assertIn("LLM plan", result["notes"])

    @override_settings(
        FILM_LLM_ENABLED=True,
        FILM_LLM_MODEL="test-model",
        OMNIROUTE={"API_KEY": "test-key"},
        FILM_PLANNER=None,
    )
    def test_build_plan_or_fallback_falls_back_when_llm_fails(self):
        from agent_app.film_planner import build_plan_or_fallback, build_fallback_plan

        # Provider exception
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.side_effect = RuntimeError("provider down")
            result = build_plan_or_fallback(
                message="bir bakkalcinin filmini yap seneryoyu sen oluştur",
                snapshot=self._snapshot_with(),
                shot=mock.MagicMock(),
                user=None,
                source="prompt",
            )

        # Should return deterministic fallback
        expected = build_fallback_plan(
            "bir bakkalcinin filmini yap seneryoyu sen oluştur",
            self._snapshot_with(),
            mock.MagicMock(),
            source="prompt",
        )
        self.assertEqual(result["entities"][0]["name"], expected["entities"][0]["name"])
        self.assertEqual(len(result["timeline_actions"]), 2)

        # Malformed JSON
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response("not json")
            result = build_plan_or_fallback(
                message="bir bakkalcinin filmini yap seneryoyu sen oluştur",
                snapshot=self._snapshot_with(),
                shot=mock.MagicMock(),
                user=None,
                source="prompt",
            )
        self.assertEqual(result["entities"][0]["name"], expected["entities"][0]["name"])

        # Schema-invalid output
        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response('{"entities": "not an array"}')
            result = build_plan_or_fallback(
                message="bir bakkalcinin filmini yap seneryoyu sen oluştur",
                snapshot=self._snapshot_with(),
                shot=mock.MagicMock(),
                user=None,
                source="prompt",
            )
        self.assertEqual(result["entities"][0]["name"], expected["entities"][0]["name"])

    @override_settings(
        FILM_LLM_ENABLED=True,
        FILM_LLM_MODEL="test-model",
        OMNIROUTE={"API_KEY": "test-key"},
        FILM_PLANNER=lambda **kwargs: {"entities": [], "scene_updates": {}, "timeline_actions": [], "notes": ["custom"]},
    )
    def test_custom_film_planner_still_has_precedence(self):
        from agent_app.film_planner import build_plan_or_fallback

        result = build_plan_or_fallback(
            message="bir bakkalcinin filmini yap seneryoyu sen oluştur",
            snapshot=self._snapshot_with(),
            shot=mock.MagicMock(),
            user=None,
            source="prompt",
        )

        # Custom planner result should be returned
        self.assertEqual(result["notes"], ["custom"])

    @override_settings(
        FILM_LLM_ENABLED=True,
        FILM_LLM_MODEL="test-model",
        OMNIROUTE={"API_KEY": "test-key"},
        FILM_PLANNER=lambda message, snapshot, shot, user, source: {"entities": [], "scene_updates": {}, "timeline_actions": [], "notes": [source]},
    )
    def test_source_is_forwarded_only_to_compatible_custom_planners(self):
        from agent_app.film_planner import build_plan_or_fallback

        # Planner accepting source should receive it
        result = build_plan_or_fallback(
            message="test",
            snapshot=self._snapshot_with(),
            shot=mock.MagicMock(),
            user=None,
            source="edit",
        )
        self.assertEqual(result["notes"], ["edit"])

    @override_settings(FILM_PLANNER=None)
    def test_invalid_source_is_rejected_before_planning(self):
        from agent_app.film_planner import build_plan_or_fallback

        with self.assertRaises(ValueError):
            build_plan_or_fallback(
                message="test",
                snapshot=self._snapshot_with(),
                shot=None,
                user=None,
                source="manual",
            )

    @override_settings(
        FILM_LLM_ENABLED=True,
        FILM_LLM_MODEL="test-model",
        OMNIROUTE={"API_KEY": "test-key"},
        FILM_PLANNER=None,
    )
    def test_edit_invented_name_does_not_create_entity(self):
        from agent_app.film_planner import build_plan_or_fallback

        # LLM returns edit plan with invented name "Bakkal" but continuity only has "Arda"
        llm_plan = {
            "entities": [
                {"name": "Bakkal", "kind": "character", "state_patch": {}, "locked_fields": []}
            ],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": ["Edit plan"],
        }

        with mock.patch("agent_app.film_planner_llm._llm_create_resilient") as mock_llm:
            mock_llm.return_value = self._make_mock_response(json.dumps(llm_plan))
            result = build_plan_or_fallback(
                message="make Bakkal taller",
                snapshot=self._snapshot_with("Arda"),
                shot=mock.MagicMock(),
                user=None,
                source="edit",
            )

        # Should fall back to deterministic (which returns empty for edit with no entity to edit)
        self.assertEqual(result["entities"], [])
