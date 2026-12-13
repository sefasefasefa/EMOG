"""Strict, deterministic describe/edit plans for the canonical film world.

A plan is data, never model prose.  Validation is deliberately performed both
here and in :func:`apply_plan`, and all application writes share one database
transaction so a rejected plan cannot leave a partially edited scene behind.
"""

import copy
import inspect
import json
import logging
import math
import re
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Q

from . import entity_system
from . import film_visual
from .film_world import (
    DEFAULT_TRANSFORM,
    MAX_RECENT_SHOTS,
    apply_world_entity_patch,
    build_continuity_snapshot,
    ensure_world_entity,
    project_entity_to_node_components,
)
from .models import (
    FilmProject,
    FilmShot,
    Scene,
    SceneBinding,
    SceneNode,
    WorldAsset,
    WorldEntity,
    WorldEntityStateRevision,
)

logger = logging.getLogger(__name__)


_TEXT_OR_NULL = {"type": ["string", "null"]}
_SCALAR = {"type": ["string", "number", "boolean", "null"]}
_STRING_LIST = {"type": "array", "items": {"type": "string", "minLength": 1}}
_VEC3 = {
    "type": "array",
    "minItems": 3,
    "maxItems": 3,
    "items": {"type": "number"},
}
_COLOR = {
    "anyOf": [
        _TEXT_OR_NULL,
        {
            "type": "array",
            "minItems": 3,
            "maxItems": 4,
            "items": {"type": "number"},
        },
    ]
}
_TRANSFORM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "position": _VEC3,
        "rotation": _VEC3,
        "scale": _VEC3,
    },
}
_POSE_BONE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "position": _VEC3,
        "rotation": _VEC3,
        "scale": _VEC3,
    },
}
# Dynamic bone/prop/color names remain valid, but every dynamic value has a
# closed schema.  No arbitrary object is accepted merely because its key is
# a legitimate canonical identifier.
_POSE_MAP_SCHEMA = {
    "type": "object",
    "additionalProperties": _POSE_BONE_SCHEMA,
}
_BONE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": _TEXT_OR_NULL,
        "parent": _TEXT_OR_NULL,
        "head": _VEC3,
        "tail": _VEC3,
        "length": {"type": "number", "minimum": 0},
        "roll": {"type": "number"},
        "rest_transform": _TRANSFORM_SCHEMA,
    },
}
_BONES_SCHEMA = {
    "anyOf": [
        {"type": "array", "items": _BONE_SCHEMA},
        {"type": "object", "additionalProperties": _BONE_SCHEMA},
    ]
}
_FACE_SCHEMA = {
    "anyOf": [
        _TEXT_OR_NULL,
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "shape": _TEXT_OR_NULL,
                "reference": _TEXT_OR_NULL,
                "features": {
                    "type": "object",
                    "additionalProperties": _SCALAR,
                },
            },
        },
    ]
}
_BODY_PROPORTIONS_SCHEMA = {
    "anyOf": [
        _TEXT_OR_NULL,
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "build": _TEXT_OR_NULL,
                "height": {"type": "number", "minimum": 0},
                "shoulder_width": {"type": "number", "minimum": 0},
                "hip_width": {"type": "number", "minimum": 0},
                "arm_length": {"type": "number", "minimum": 0},
                "leg_length": {"type": "number", "minimum": 0},
                "measurements": {
                    "type": "object",
                    "additionalProperties": {"type": "number"},
                },
            },
        },
    ]
}
_OUTFIT_VALUE_SCHEMA = {
    "anyOf": [
        _TEXT_OR_NULL,
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "color": _COLOR,
                "material": _TEXT_OR_NULL,
                "style": _TEXT_OR_NULL,
                "pattern": _TEXT_OR_NULL,
                "details": {
                    "type": "object",
                    "additionalProperties": _SCALAR,
                },
            },
        },
    ]
}
_ACCESSORIES_SCHEMA = {
    "anyOf": [
        _OUTFIT_VALUE_SCHEMA,
        {"type": "array", "items": _OUTFIT_VALUE_SCHEMA},
    ]
}
_SURFACE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "color": _COLOR,
        "metalness": {"type": "number", "minimum": 0, "maximum": 1},
        "roughness": {"type": "number", "minimum": 0, "maximum": 1},
    },
}
_HAIR_SCHEMA = {
    "anyOf": [
        _TEXT_OR_NULL,
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "color": _COLOR,
                "style": _TEXT_OR_NULL,
                "length": _TEXT_OR_NULL,
                "texture": _TEXT_OR_NULL,
            },
        },
    ]
}
_SKIN_SCHEMA = {
    "anyOf": [
        _TEXT_OR_NULL,
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"color": _COLOR, "tone": _TEXT_OR_NULL},
        },
    ]
}
_APPEARANCE_MATERIAL_SCHEMA = {"anyOf": [_TEXT_OR_NULL, _SURFACE_SCHEMA]}
_CONSTRAINT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["type"],
    "properties": {
        "type": {"type": "string", "minLength": 1},
        "target": _TEXT_OR_NULL,
        "body_a": _TEXT_OR_NULL,
        "body_b": _TEXT_OR_NULL,
        "anchor": _VEC3,
        "axis": _VEC3,
        "limits": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "min": {"type": "number"},
                "max": {"type": "number"},
            },
        },
        "stiffness": {"type": "number", "minimum": 0},
        "damping": {"type": "number", "minimum": 0},
    },
}
_IMPULSE_PROPERTIES = {
    "enabled": {"type": "boolean"},
    "force": _VEC3,
    "torque": _VEC3,
    "duration": {"type": "number", "minimum": 0},
}
_TIMELINE_PARAMS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": _IMPULSE_PROPERTIES,
}
_PHYSICS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "enabled": {"type": "boolean"},
        "body": _TEXT_OR_NULL,
        "mass": {"type": ["number", "null"], "minimum": 0},
        "collider": _TEXT_OR_NULL,
        "constraints": {"type": "array", "items": _CONSTRAINT_SCHEMA},
        "gravity": _VEC3,
        "damping": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "velocity": _VEC3,
        "angular_velocity": _VEC3,
        "last_impulse": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "properties": _IMPULSE_PROPERTIES,
        },
    },
}
_KEYFRAME_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "anyOf": [{"required": ["time"]}, {"required": ["t"]}],
    "properties": {
        "time": {"type": "number", "minimum": 0, "maximum": 36000},
        "t": {"type": "number", "minimum": 0, "maximum": 36000},
        "node_id": {"type": ["string", "number", "null"]},
        "target_node_id": {"type": ["string", "number", "null"]},
        "target": _TEXT_OR_NULL,
        "action": _TEXT_OR_NULL,
        "params": _TIMELINE_PARAMS_SCHEMA,
        "transform": _TRANSFORM_SCHEMA,
        "pose": _POSE_MAP_SCHEMA,
        "physics": _PHYSICS_SCHEMA,
    },
}
_RENDER_MATERIAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        **_SURFACE_SCHEMA["properties"],
        "texture_asset_id": {"type": ["string", "null"], "minLength": 1},
    },
}

_CAMERA_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "position": _VEC3,
        "rotation": _VEC3,
        "target": _VEC3,
        "look_at": _VEC3,
        "fov": {"type": "number", "minimum": 1, "maximum": 179},
        "near": {"type": "number", "minimum": 0.000001},
        "far": {"type": "number", "minimum": 0.000001},
    },
}
_ENVIRONMENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "background": _COLOR,
        "preset": {"type": ["string", "null"], "maxLength": 120},
        "ambient_color": _COLOR,
        "ambient_intensity": {"type": "number", "minimum": 0},
        "fog": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "color": _COLOR,
                "near": {"type": "number", "minimum": 0},
                "far": {"type": "number", "minimum": 0},
                "density": {"type": "number", "minimum": 0},
            },
        },
    },
}

_SCREEN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "app": {"type": ["string", "null"]},
        "from": {"type": ["string", "null"]},
        "text": {"type": ["string", "null"]},
    },
}
_PROP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "class": {"type": ["string", "null"]},
        "state": {"type": ["string", "null"]},
        "open": {"type": "boolean"},
        "screen": _SCREEN_SCHEMA,
        "asset_id": {"type": ["string", "null"], "minLength": 1},
        "transform": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "attach_to": {"type": ["string", "null"]},
                "position": _VEC3,
                "rotation": _VEC3,
                "scale": _VEC3,
            },
        },
    },
}
_STATE_PATCH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "identity": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string"},
                "class": {"type": ["string", "null"]},
                "face": _FACE_SCHEMA,
                "body_proportions": _BODY_PROPORTIONS_SCHEMA,
                "voice_id": {"type": ["string", "null"]},
                "locked_fields": _STRING_LIST,
            },
        },
        "appearance": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "outfit": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        key: _OUTFIT_VALUE_SCHEMA
                        for key in (
                            "tshirt",
                            "shirt",
                            "pants",
                            "shoes",
                            "coat",
                            "jacket",
                            "dress",
                            "skirt",
                            "hat",
                            "accessories",
                        )
                    },
                },
                "colors": {
                    "type": "object",
                    "additionalProperties": _COLOR,
                },
                "hair": _HAIR_SCHEMA,
                "skin": _SKIN_SCHEMA,
                "material": _APPEARANCE_MATERIAL_SCHEMA,
                "accessories": _ACCESSORIES_SCHEMA,
            },
        },
        "transform": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "position": _VEC3,
                "rotation": _VEC3,
                "scale": _VEC3,
            },
        },
        "skeleton": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "rig": _TEXT_OR_NULL,
                "pose": _POSE_MAP_SCHEMA,
                "bones": _BONES_SCHEMA,
            },
        },
        "model": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "primary_asset_id": {"type": ["string", "null"], "minLength": 1},
                "representation": {"type": ["string", "null"]},
                "source_assets": _STRING_LIST,
                "conversion_status": {"type": ["string", "null"]},
            },
        },
        "props": {"type": "object", "additionalProperties": _PROP_SCHEMA},
        "audio": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "voice_id": {"type": ["string", "null"]},
                "active_cues": {"type": "array", "items": {"type": "string"}},
            },
        },
        "continuity": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "last_seen_shot": {"type": ["string", "null"]},
                "facts": {"type": "array", "items": {"type": "string"}},
            },
        },
        "animation": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "clips": {"type": "array", "items": {"type": "string"}},
                "active": _TEXT_OR_NULL,
                "active_action": _TEXT_OR_NULL,
                "pose": _POSE_MAP_SCHEMA,
                "keyframes": {"type": "array", "items": _KEYFRAME_SCHEMA},
                "last_duration": {"type": "number", "minimum": 0},
            },
        },
        "physics": _PHYSICS_SCHEMA,
        "render": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "visible": {"type": "boolean"},
                "material": _RENDER_MATERIAL_SCHEMA,
            },
        },
    },
}

PLAN_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["entities", "scene_updates", "timeline_actions", "notes"],
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "kind", "state_patch"],
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 200},
                    "kind": {
                        "type": "string",
                        "enum": [choice[0] for choice in WorldEntity.KIND_CHOICES],
                    },
                    "state_patch": _STATE_PATCH_SCHEMA,
                    "locked_fields": _STRING_LIST,
                },
            },
        },
        "scene_updates": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "environment": _ENVIRONMENT_SCHEMA,
                "camera": _CAMERA_SCHEMA,
            },
        },
        "timeline_actions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["time", "action", "target", "params"],
                "properties": {
                    "time": {"type": "number", "minimum": 0, "maximum": 36000},
                    "action": {
                        "type": "string",
                        "enum": list(entity_system.ACTION_TEMPLATES),
                    },
                    "target": {"type": "string", "minLength": 1, "maxLength": 200},
                    "params": _TIMELINE_PARAMS_SCHEMA,
                },
            },
        },
        "notes": {
            "type": "array",
            "items": {"type": "string", "maxLength": 2000},
        },
        "suggestions": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "kind"],
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 200},
                    "kind": {"type": "string", "enum": [choice[0] for choice in WorldEntity.KIND_CHOICES]},
                    "label": {"type": "string", "maxLength": 200},
                },
            },
        },
    },
}


_DEFAULT_CAMERA = {
    "position": [3, 2, 4],
    "target": [0, 1, 0],
    "fov": 50,
    "near": 0.01,
    "far": 2000,
}


def _type_matches(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return False


def _validate_json_value(value, path="plan", seen=None):
    """Reject Python-only/non-finite values before schema validation."""
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, (int, float)):
        try:
            finite = math.isfinite(float(value))
        except (OverflowError, TypeError, ValueError) as exc:
            raise ValueError(f"{path} must be a finite JSON number") from exc
        if not finite:
            raise ValueError(f"{path} must be a finite JSON number")
        return
    if seen is None:
        seen = set()
    if isinstance(value, (dict, list)):
        identity = id(value)
        if identity in seen:
            raise ValueError(f"{path} must not contain cyclic values")
        seen.add(identity)
        try:
            if isinstance(value, dict):
                for key, item in value.items():
                    if not isinstance(key, str):
                        raise ValueError(f"{path} object keys must be strings")
                    _validate_json_value(item, f"{path}.{key}", seen)
            else:
                for index, item in enumerate(value):
                    _validate_json_value(item, f"{path}[{index}]", seen)
        finally:
            seen.remove(identity)
        return
    raise ValueError(f"{path} must contain JSON values only")


def _manual_schema_validate(value, schema, path="plan"):
    """Validate the JSON-schema subset used by ``PLAN_SCHEMA``.

    This runs even when jsonschema is installed, making the no-dependency path
    identical for every allowlist, nested type and numeric constraint.
    """
    alternatives = schema.get("anyOf")
    if alternatives:
        # ``anyOf`` only decides whether the value matches one branch; the
        # sibling keywords of the parent schema still have to be enforced.
        # Returning early here would let nested extras slip through.
        for alternative in alternatives:
            try:
                _manual_schema_validate(value, alternative, path)
            except ValueError:
                continue
            break
        else:
            raise ValueError(f"{path} does not match an allowed schema")

    expected = schema.get("type")
    if expected is not None:
        expected_types = expected if isinstance(expected, list) else [expected]
        if not any(_type_matches(value, item) for item in expected_types):
            raise ValueError(f"{path} has the wrong type")

    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} is not an allowed value")

    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise ValueError(f"{path} must not be empty")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ValueError(f"{path} is too long")
        if schema.get("minLength") and not value.strip():
            raise ValueError(f"{path} must not be blank")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{path} is below its minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{path} is above its maximum")

    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise ValueError(f"{path} has too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ValueError(f"{path} has too many items")
        item_schema = schema.get("items")
        if item_schema is not None:
            for index, item in enumerate(value):
                _manual_schema_validate(item, item_schema, f"{path}[{index}]")

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for required in schema.get("required", []):
            if required not in value:
                raise ValueError(f"{path}.{required} is required")
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                _manual_schema_validate(item, properties[key], f"{path}.{key}")
            elif additional is False:
                raise ValueError(f"{path}.{key} is not allowed")
            elif isinstance(additional, dict):
                _manual_schema_validate(item, additional, f"{path}.{key}")


def _validate_action_params(action):
    definition = entity_system.ACTION_TEMPLATES[action["action"]]
    impulse = definition.get("physics_impulse") or {}
    allowed = set(impulse) if impulse else set()
    unexpected = set(action["params"]) - allowed
    if unexpected:
        names = ", ".join(sorted(unexpected))
        raise ValueError(
            f"timeline action {action['action']!r} does not support params: {names}"
        )


def validate_plan(plan):
    """Return a defensive copy of a valid plan, or raise ``ValueError``."""
    _validate_json_value(plan)
    _manual_schema_validate(plan, PLAN_SCHEMA)
    for action in plan["timeline_actions"]:
        _validate_action_params(action)

    # Camera clipping planes are related fields, so this cannot be expressed by
    # the individual numeric schemas above.
    camera = plan["scene_updates"].get("camera", {})
    if "near" in camera and "far" in camera and camera["far"] <= camera["near"]:
        raise ValueError("scene_updates.camera.far must be greater than near")

    try:
        import jsonschema  # type: ignore
    except ImportError:
        pass
    else:
        try:
            jsonschema.validate(instance=plan, schema=PLAN_SCHEMA)
        except jsonschema.ValidationError as exc:
            raise ValueError(f"invalid plan: {exc.message}") from exc
    return copy.deepcopy(plan)


_COLORS = {
    "kırmızı": "red",
    "kirmizi": "red",
    "red": "red",
    "mavi": "blue",
    "blue": "blue",
    "yeşil": "green",
    "yesil": "green",
    "green": "green",
    "sarı": "yellow",
    "sari": "yellow",
    "yellow": "yellow",
    "siyah": "black",
    "black": "black",
    "beyaz": "white",
    "white": "white",
    "mor": "purple",
    "purple": "purple",
    "turuncu": "orange",
    "orange": "orange",
    "pembe": "pink",
    "pink": "pink",
    "gri": "gray",
    "gray": "gray",
    "grey": "gray",
}


def canonical_color_name(name):
    """Return the canonical English color name for a color word.

    Unknown words are returned case-folded and unchanged, so the caller
    can decide what to do with them.
    """
    key = str(name or "").strip().casefold()
    return _COLORS.get(key, key)


def _snapshot_entity_names(snapshot):
    entities = snapshot.get("entities", [])
    if not isinstance(entities, list):
        return []
    names = []
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        name = entity.get("name", entity.get("canonical_name"))
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


# A colour only becomes an edit when the sentence also says what is coloured.
# Without that explicit context the fallback would invent wardrobe changes.
_COLOR_TARGETS = (
    "tişört",
    "tshirt",
    "t-shirt",
    "gömlek",
    "gomlek",
    "shirt",
    "elbise",
    "dress",
    "pantolon",
    "pants",
    "etek",
    "skirt",
    "ayakkabı",
    "ayakkabi",
    "shoes",
    "ceket",
    "jacket",
    "mont",
    "coat",
    "kıyafet",
    "kiyafet",
    "outfit",
    "clothing",
    "renk",
    "rengi",
    "color",
    "giyiyor",
    "giyin",
    "giydi",
    "wear",
    "wearing",
)
_PHONE_TOKENS = ("telefon", "phone")
_MESSAGE_TOKENS = ("mesaj", "message")
_NEGATION_RE = re.compile(
    r"(?<!\w)(yok|yoktur|değil|deyil|olmıyor|olmuyor|hayır|not|never|no)(?!\w)",
    re.IGNORECASE,
)
_CLAUSE_BOUNDARY_RE = re.compile(
    r"[,;]|(?<!\w)(?:ve|veya|and|or|but|ama|fakat|ancak|ya\s+da)(?!\w)",
    re.IGNORECASE,
)
_PHONE_OPEN_RE = re.compile(
    r"(?<!\w)(açıyor|aciyor|açılıyor|acilmiyor|açık|acik|açtı|acti|acildi|"
    r"açildi|turned on|turns on|is on|opens|opened|open|aç)(?!\w)"
)
_QUOTED_RE = re.compile(r'"([^"\n]+)"|“([^”\n]+)”|\'([^\'\n]+)\'|«([^»\n]+)»')
# Words that introduce a character ("Karakter Arda ...") rather than naming
# one.  The entity detector uses them as context, and the advisory suggestion
# detector must never offer them as a character name: "Karakter" is the
# Turkish word for "character", not a person's name.  The list is the single
# source of truth for both the context regex and the suggestion stoplist, so
# the two can never drift apart.
_CHARACTER_CONTEXT_WORDS = (
    "karakter",
    "character",
    "kişi",
    "kisi",
    "person",
    "actor",
    "oyuncu",
)
_CHARACTER_CONTEXT_RE = re.compile(
    r"(?<!\w)(?i:%s)(?!\w)\s+" % "|".join(
        re.escape(word) for word in _CHARACTER_CONTEXT_WORDS
    )
    + r"([A-ZÇĞİÖŞÜ][\wÇĞİÖŞÜçğıöşü-]*)"
)
# Turkish possessive/case suffixes may follow a canonical name.  The bare
# suffix forms are deliberately excluded: "Ar" must not match the "Arda" of
# "Ardahan" just because "Ar" + "da" is a legal-looking suffix.
_NAME_SUFFIX_PATTERN = (
    r"(?:['’](?:nın|nin|nun|nün|ın|in|un|ün|sı|si|su|sü|sını|sini|sunu|sünu|"
    r"daki|eki|lar|ler)"
    r"|y(?:ın|in|un|ün|ı|i|u|ü))?"
)


def _contains_token(text, tokens):
    """Casefolded prefix match anchored at a word start."""
    return _find_token(text, tokens) is not None


def _find_token(text, tokens):
    """Return the earliest casefolded token match anchored at a word start."""
    best = None
    for token in tokens:
        match = re.search(rf"(?<!\w){re.escape(token)}", text)
        if match and (best is None or match.start() < best.start()):
            best = match
    return best


def _is_negated(text, start, end, window=16):
    """True when a same-clause negation appears near a matched phrase."""
    previous_boundary = None
    for boundary in _CLAUSE_BOUNDARY_RE.finditer(text, 0, start):
        previous_boundary = boundary
    clause_start = previous_boundary.end() if previous_boundary else 0
    next_boundary = _CLAUSE_BOUNDARY_RE.search(text, end)
    clause_end = next_boundary.start() if next_boundary else len(text)

    before = text[max(clause_start, start - window):start]
    after = text[end:min(clause_end, end + window)]
    return bool(_NEGATION_RE.search(before) or _NEGATION_RE.search(after))


def _detect_color(folded):
    """Return the canonical colour of an explicit wardrobe edit, or ``None``."""
    matches = []
    for token, canonical in _COLORS.items():
        match = re.search(rf"(?<!\w){re.escape(token)}(?!\w)", folded)
        if match:
            matches.append((match.start(), match.end(), canonical))
    if not matches:
        return None
    start, end, canonical = min(matches, key=lambda item: (item[0], -item[1]))
    if not _contains_token(folded, _COLOR_TARGETS):
        return None
    if _is_negated(folded, start, end):
        return None
    return canonical


def _quoted_match(message):
    return _QUOTED_RE.search(message)


def _detect_phone(message, folded):
    """Return the phone patch of an explicit phone edit, or ``None``."""
    if not _contains_token(folded, _PHONE_TOKENS):
        return None

    phone = {}
    open_match = _PHONE_OPEN_RE.search(folded)
    if open_match and not _is_negated(folded, open_match.start(), open_match.end()):
        phone["state"] = "on"

    screen = {}
    quoted = _quoted_match(message)
    text = None
    if quoted is not None and not _is_negated(message, quoted.start(), quoted.end()):
        text = next((group.strip() for group in quoted.groups() if group), None)
    if text is None:
        text_match = re.search(
            r"ekranda\s+(.+?)\s+(?:yazıyor|yaziyor|yazar)\b",
            message,
            flags=re.IGNORECASE,
        )
        if text_match and not _is_negated(
            message, text_match.start(), text_match.end()
        ):
            text = text_match.group(1).strip()

    message_match = _find_token(folded, _MESSAGE_TOKENS)
    message_ok = bool(message_match) and not _is_negated(
        folded, message_match.start(), message_match.end()
    )
    if text or message_ok:
        screen["app"] = "messages"
    if text:
        screen["text"] = text

    if screen.get("app"):
        anne_match = re.search(r"(?<!\w)anne", folded)
        if anne_match and not _is_negated(
            folded, anne_match.start(), anne_match.end()
        ):
            screen["from"] = "Anne"

    if screen:
        phone["screen"] = screen
    return phone or None


def _match_snapshot_name(folded, snapshot):
    """Find the canonical name that the message mentions exactly.

    Names match as whole words (allowing Turkish possessive suffixes), so a
    shorter name is never selected for a longer, different one.
    """
    best = None
    for index, name in enumerate(_snapshot_entity_names(snapshot)):
        pattern = (
            rf"(?<!\w){re.escape(name.casefold())}"
            rf"{_NAME_SUFFIX_PATTERN}(?!\w)"
        )
        match = re.search(pattern, folded)
        if not match:
            continue
        candidate = (match.start(), -len(name), index, name)
        if best is None or candidate < best:
            best = candidate
    return best[3] if best else None


def _fallback_name(message, folded, snapshot):
    """Resolve the entity a fallback edit may apply to.

    A canonical name is only ever taken from two places:

    * an explicit character-creation context ("Karakter Arda"), which is the
      only way the fallback may introduce a new entity, and
    * an exact, boundary-safe match of a canonical name that already exists
      in the bounded continuity snapshot.

    An arbitrary capitalized word is never treated as a character name: an
    unrecognized target has to produce an empty plan instead of a guessed
    entity.
    """
    context_match = _CHARACTER_CONTEXT_RE.search(message)
    if context_match:
        return context_match.group(1), True

    snapshot_name = _match_snapshot_name(folded, snapshot)
    if snapshot_name:
        return snapshot_name, False

    return None, False


# Fixed vocabulary for generic scene requests. It includes common suffixed
# Turkish forms explicitly; there is no suffix-stripping rule.
_SCENE_DESCRIPTION_TOKENS = (
    # Turkish
    "film",
    "sahne",
    "senaryo",
    "seneryo",
    "seneryoyu",
    "kamera",
    "mekan",
    "ortam",
    # English
    "film",
    "scene",
    "storyboard",
    "shot",
    "camera",
    "environment",
)


def _is_scene_description_request(message: str) -> bool:
    """Return True if the message is a generic scene/film creation request.

    Uses a fixed token vocabulary to avoid broad arbitrary-name inference.
    """
    if not isinstance(message, str):
        return False
    folded = message.casefold()
    for token in _SCENE_DESCRIPTION_TOKENS:
        # Match token at a word start; suffixed forms are listed explicitly.
        if re.search(rf"(?<!\w){re.escape(token)}", folded):
            return True
    return False


def _fallback_scene_target_name(message: str, folded: str, snapshot: dict) -> str:
    """Resolve the target entity name for a generic scene description.

    Precedence:
    1. Exact boundary-safe match of a kind == "character" in continuity.
    2. Explicit "Karakter <Name>" / equivalent context match.
    3. Otherwise the literal "Ana Karakter".
    """
    # 1. Exact boundary-safe match of a character in continuity
    entities = snapshot.get("entities", [])
    if isinstance(entities, list):
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            if entity.get("kind") == "character":
                name = entity.get("name") or entity.get("canonical_name")
                if isinstance(name, str) and name.strip():
                    pattern = (
                        rf"(?<!\w){re.escape(name.casefold())}"
                        rf"{_NAME_SUFFIX_PATTERN}(?!\w)"
                    )
                    if re.search(pattern, folded):
                        return name.strip()

    # 2. Explicit "Karakter <Name>" / equivalent context match
    context_match = _CHARACTER_CONTEXT_RE.search(message)
    if context_match:
        return context_match.group(1)

    # 3. Default neutral name
    return "Ana Karakter"


_SUGGESTION_STOPWORDS = frozenset({
    "the", "a", "an", "in", "on", "at", "i", "im", "my", "and", "but", "then",
    "when", "while", "after", "before", "bright", "light", "dark", "camera",
    "scene", "shot", "film", "studio", "render", "model", "asset", "ok",
    "hayir", "evet", "bir", "bu", "su", "ve", "ile", "icin", "da", "de",
    "dolayi", "sonra", "once", "yani", "gibi", "kadar", "hangi", "her",
    "bazi", "tamam", "lutfen", "istersen",
})


def build_fallback_suggestions(message, snapshot):
    """Return advisory entity suggestions for names the offline fallback saw.

    A suggestion is never applied on its own: the user has to approve it.
    """
    if not isinstance(message, str) or not isinstance(snapshot, dict):
        return []
    existing = {name.casefold() for name in _snapshot_entity_names(snapshot)}
    blocked = set(_SUGGESTION_STOPWORDS)
    # A context word is never a character name, so it is never suggested.
    blocked.update(_CHARACTER_CONTEXT_WORDS)
    blocked.update(str(key).casefold() for key in _COLORS)
    blocked.update(str(value).casefold() for value in _COLORS.values())
    blocked.update(str(target).casefold() for target in _COLOR_TARGETS)
    blocked.discard("")
    suggestions = []
    seen = set()
    for token in re.findall(r"[^\W\d_]+", message, flags=re.UNICODE):
        if len(token) < 3 or not token[0].isupper():
            continue
        if len(token) > 1 and token.isupper():
            continue
        folded = token.casefold()
        if folded in blocked or folded in existing or folded in seen:
            continue
        seen.add(folded)
        suggestions.append(
            {"name": token, "kind": "character", "label": "%s karakterini sahneye ekle" % token}
        )
        if len(suggestions) >= 3:
            break
    return suggestions


def build_fallback_plan(message, snapshot, shot, *, source="prompt"):
    """Build a small offline plan for common name/color/phone instructions.

    When ``source == "prompt"`` and the message is a generic scene description
    request, a playable scene plan with environment, camera, and motion actions
    is produced.  When ``source == "edit"``, only the narrow edit behaviour is
    preserved (no neutral entity or generic scene actions are created).
    """
    # shot is intentionally unused for the deterministic fallback path; it is
    # only needed to read the timeline duration when building a generic scene.
    if not isinstance(message, str):
        raise ValueError("message must be a string")
    if not isinstance(snapshot, dict):
        raise ValueError("snapshot must be an object")

    folded = message.casefold()
    patch = {}

    color = _detect_color(folded)
    if color:
        patch["appearance"] = {"outfit": {"tshirt": color}}

    phone = _detect_phone(message, folded)
    if phone:
        patch["props"] = {"phone_01": phone}

    name, explicit_context = _fallback_name(message, folded, snapshot)
    entities = []
    timeline_actions = []
    scene_updates = {}
    notes = []

    # Generic scene description fallback (only for prompt source)
    if source == "prompt" and _is_scene_description_request(message):
        target_name = _fallback_scene_target_name(message, folded, snapshot)
        entities.append(
            {"name": target_name, "kind": "character", "state_patch": {}}
        )
        # Environment update
        scene_updates["environment"] = {
            "preset": "indoor",
            "background": [0.1, 0.1, 0.15, 1.0],
            "ambient_intensity": 0.8,
        }
        # Camera update
        scene_updates["camera"] = {
            "position": [3.0, 2.0, 4.0],
            "target": [0.0, 1.0, 0.0],
            "fov": 50.0,
            "near": 0.01,
            "far": 2000.0,
        }
        # Two run actions at time 0 and at 60% of timeline duration
        timeline_duration = 10.0
        if shot is not None:
            try:
                scene_settings = getattr(shot, "scene", None)
                if scene_settings is not None:
                    settings_dict = getattr(scene_settings, "settings", None)
                    if isinstance(settings_dict, dict):
                        timeline = settings_dict.get("timeline")
                        if isinstance(timeline, dict):
                            dur = timeline.get("duration")
                            if isinstance(dur, (int, float)):
                                timeline_duration = float(dur)
            except Exception:
                pass
        # Two run keyframes: t=0 and t=60% of the normalized timeline duration.
        t1 = 0.0
        t2 = timeline_duration * 0.6
        timeline_actions = [
            {"time": t1, "action": "run", "target": target_name, "params": {}},
            {"time": t2, "action": "run", "target": target_name, "params": {}},
        ]
        notes.append("Generic scene description: created playable scene with motion")
    else:
        # Preserve the existing narrow edit behaviour exactly
        if name and (patch or explicit_context):
            entities.append(
                {"name": name, "kind": "character", "state_patch": patch}
            )

    return validate_plan(
        {
            "entities": entities,
            "scene_updates": scene_updates,
            "timeline_actions": timeline_actions,
            "notes": notes,
            "suggestions": build_fallback_suggestions(message, snapshot),
        }
    )


def _normalize_attachment_asset_ids(attachment_asset_ids):
    """Validate and canonicalize WorldAsset ids handed to a planner.

    Only plain UUID strings are accepted, so a planner can never receive an
    arbitrary URL, a file path or an unvalidated request object.
    """
    if attachment_asset_ids is None:
        return None
    if not isinstance(attachment_asset_ids, (list, tuple)):
        raise ValueError("attachment_asset_ids must be a list of WorldAsset ids")
    normalized = []
    for value in attachment_asset_ids:
        if not isinstance(value, str):
            raise ValueError(
                "attachment_asset_ids must contain WorldAsset id strings"
            )
        try:
            normalized.append(str(UUID(value)))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(
                "attachment_asset_ids must contain valid WorldAsset UUIDs"
            ) from exc
    return normalized


def _planner_accepts_keyword(planner, keyword):
    """Report whether a configured planner can receive ``keyword``."""
    try:
        parameters = inspect.signature(planner).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(keyword)
    if parameter is not None:
        return parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    return any(
        item.kind is inspect.Parameter.VAR_KEYWORD
        for item in parameters.values()
    )


_PLANNING_SOURCES = ("prompt", "edit")


def _built_in_llm_plan(*, message, snapshot, shot, source, fallback_plan):
    """Return the built-in LLM plan when this request may use it, else ``None``.

    The built-in planner is only attempted for complete Film World requests
    (``shot`` is set) with a configured provider, and only where the
    deterministic fallback cannot already answer narrowly: generic scene
    descriptions for prompt sources, and edits for which the fallback found
    no entity to edit.  This ordering keeps narrow deterministic edits fast
    and prevents a provider outage from turning a known edit into a failed
    request.
    """
    if not getattr(settings, "FILM_LLM_ENABLED", False):
        return None
    if shot is None:
        return None
    omni = getattr(settings, "OMNIROUTE", None) or {}
    api_key = omni.get("API_KEY") if isinstance(omni, dict) else None
    model = getattr(settings, "FILM_LLM_MODEL", "") or ""
    if not model or not api_key:
        return None
    if source == "prompt":
        if not _is_scene_description_request(message):
            return None
    elif fallback_plan.get("entities"):
        # A deterministic edit already resolved a known entity.
        return None

    from .film_planner_llm import build_llm_plan

    return build_llm_plan(message=message, snapshot=snapshot, source=source)


def build_plan_or_fallback(
    *, message, snapshot, shot, user, attachment_asset_ids=None, source="prompt"
):
    """Build a validated plan, using the deterministic offline fallback.

    ``source`` is keyword-only and must be exactly ``"prompt"`` or ``"edit"``;
    it selects which playability rules apply and is forwarded to the
    deterministic fallback and to custom planners whose signature accepts it.

    ``attachment_asset_ids`` carries the canonical ids of the attachments the
    caller already validated (owner and project scoped).  The deterministic
    fallback may ignore them.  A configured ``FILM_PLANNER`` receives them
    only when its signature accepts the keyword, so planners written before
    this option keep working unchanged.

    ``FILM_PLANNER`` may point to a callable planner for deployments that
    provide one.  Its output is never trusted directly: the same strict
    validator used by the offline path is applied before it can reach the
    world write path.

    ``source`` must be "prompt" (scene creation) or "edit" (targeted edit).
    """
    # Validate source before any planner is invoked
    if source not in ("prompt", "edit"):
        raise ValueError(f"unsupported source: {source!r}")

    normalized_ids = _normalize_attachment_asset_ids(attachment_asset_ids)
    planner = getattr(settings, "FILM_PLANNER", None)

    # Custom planner branch - keep it first for deployment overrides
    if planner is not None:
        if not callable(planner):
            raise ValueError("FILM_PLANNER must be callable")
        planner_kwargs = {
            "message": message,
            "snapshot": snapshot,
            "shot": shot,
            "user": user,
        }
        # Forward source only to compatible custom planners
        if _planner_accepts_keyword(planner, "source"):
            planner_kwargs["source"] = source
        if normalized_ids is not None and _planner_accepts_keyword(
            planner, "attachment_asset_ids"
        ):
            planner_kwargs["attachment_asset_ids"] = normalized_ids
        try:
            plan = planner(**planner_kwargs)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("film planner failed") from exc
        plan = validate_plan(plan)
        if not plan.get("suggestions"):
            suggestions = build_fallback_suggestions(message, snapshot)
            if suggestions:
                plan = validate_plan({**plan, "suggestions": suggestions})
        return plan

    # No custom planner: build deterministic fallback first
    fallback_plan = build_fallback_plan(message, snapshot, shot, source=source)

    # Attempt built-in LLM only when all conditions are met
    if (
        getattr(settings, "FILM_LLM_ENABLED", False)
        and shot is not None
        and getattr(settings, "FILM_LLM_MODEL", None)
        and getattr(settings, "OMNIROUTE", {}).get("API_KEY")
        and (
            (source == "prompt" and _is_scene_description_request(message))
            or (source == "edit" and not fallback_plan.get("entities"))
        )
    ):
        from agent_app.film_planner_llm import build_llm_plan

        llm_plan = build_llm_plan(message=message, snapshot=snapshot, source=source)
        if llm_plan is not None:
            return llm_plan

    # Validate fallback through existing path and preserve advisory suggestions
    return fallback_plan


def _ownership_and_scene(project, shot, user, scene_updates):
    if getattr(project, "user_id", None) != getattr(user, "id", None):
        raise ValueError("user does not own the film project")
    if getattr(shot, "project_id", None) != project.id:
        raise ValueError("shot belongs to a different film project")
    if shot.sequence.project_id != project.id:
        raise ValueError("shot sequence belongs to a different film project")

    scene = shot.scene
    if scene is None:
        name = scene_updates.get("name") or shot.title or f"Shot {shot.order}"
        scene = Scene.objects.create(
            user=user,
            name=name,
            settings={
                "timeline": entity_system.normalize_timeline(None),
                "camera": copy.deepcopy(_DEFAULT_CAMERA),
                "environment": {},
            },
        )
        shot.scene = scene
        shot.save(update_fields=["scene", "updated_at"])
    else:
        scene = Scene.objects.select_for_update().get(id=scene.id)
        if scene.user_id != user.id:
            raise ValueError("shot scene is not owned by the project user")
    return scene


def _asset_from_reference(reference, *, project, entity, user):
    if reference in (None, ""):
        return None
    try:
        asset_id = UUID(str(reference))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("world asset reference must be a valid UUID") from exc
    try:
        asset = WorldAsset.objects.select_for_update().select_related(
            "scene_asset", "scene_asset__scene"
        ).get(id=asset_id, project=project)
    except WorldAsset.DoesNotExist as exc:
        raise ValueError("world asset must belong to the entity's project") from exc
    if asset.world_entity_id not in (None, entity.id):
        raise ValueError("world asset belongs to a different world entity")
    scene_asset = asset.scene_asset
    if scene_asset is not None:
        if scene_asset.user_id != user.id:
            raise ValueError("scene asset is not owned by the project user")
        if scene_asset.scene is not None and scene_asset.scene.user_id != user.id:
            raise ValueError("scene asset library is not owned by the project user")
    return asset


def _validate_patch_assets(patch, *, project, entity, user):
    """Validate every asset reference the state schema accepts.

    ``model``, ``props`` and ``render`` may all carry asset ids, so each one
    has to pass the same UUID/project/entity/owner checks before any state is
    written.
    """
    model = patch.get("model") or {}
    if isinstance(model, dict):
        _asset_from_reference(
            model.get("primary_asset_id"), project=project, entity=entity, user=user
        )
        for reference in model.get("source_assets") or []:
            _asset_from_reference(reference, project=project, entity=entity, user=user)

    props = patch.get("props") or {}
    if isinstance(props, dict):
        for prop in props.values():
            if isinstance(prop, dict):
                _asset_from_reference(
                    prop.get("asset_id"), project=project, entity=entity, user=user
                )

    render = patch.get("render") or {}
    if isinstance(render, dict):
        material = render.get("material") or {}
        if isinstance(material, dict):
            _asset_from_reference(
                material.get("texture_asset_id"),
                project=project,
                entity=entity,
                user=user,
            )


def _has_explicit_position(entity):
    """True when the canonical world carries an explicit transform position."""
    return "position" in _explicit_transform_keys(entity)


def _explicit_transform_keys(entity):
    """Return the transform keys the canonical world sets explicitly.

    A key is explicit when either the entity's canonical state or its
    canonical components carry it. A key that is only a projection default
    is not explicit, so the node's own value survives.
    """
    keys = set()
    for source in (entity.components, entity.state):
        if not isinstance(source, dict):
            continue
        transform = source.get("transform")
        if isinstance(transform, dict):
            keys.update(key for key in transform if key in DEFAULT_TRANSFORM)
    return keys


def _grid_slot(scene):
    """Return the deterministic grid position for a newly bound entity."""
    index = SceneBinding.objects.filter(scene=scene).count()
    return [
        round((index % 4) * 1.6 - 2.4, 6),
        0.0,
        round((index // 4) * 1.6 - 1.2, 6),
    ]


def _upsert_entity_node(scene, entity, *, project, user, notes=None):
    model = entity.state.get("model", {})
    world_asset = _asset_from_reference(
        model.get("primary_asset_id"), project=project, entity=entity, user=user
    )
    binding = (
        SceneBinding.objects.filter(scene=scene, world_entity=entity)
        .order_by("created_at", "id")
        .first()
    )
    if binding is None:
        binding_created_now = True
        node = SceneNode(scene=scene, name=entity.canonical_name, node_type="object")
        binding = SceneBinding(scene=scene, node=node, world_entity=entity)
    else:
        binding_created_now = False
        node = SceneNode.objects.select_for_update().get(id=binding.node_id)
        if node.scene_id != scene.id:
            raise ValueError("scene binding node belongs to a different scene")
        if world_asset is None and binding.world_asset_id:
            world_asset = _asset_from_reference(
                str(binding.world_asset_id), project=project, entity=entity, user=user
            )

    if world_asset is None:
        # A Film entity has no model file of its own. Give it a procedural
        # stand-in so the viewport can draw it, and record the stand-in as a
        # real asset pair. The canonical primary asset stays untouched.
        world_asset = film_visual.ensure_entity_representation(
            entity, scene, project=project, user=user, notes=notes
        )

    if world_asset is not None and world_asset.world_entity_id is None:
        world_asset.world_entity = entity
        world_asset.save(update_fields=["world_entity", "updated_at"])

    previous_transform = (
        copy.deepcopy(node.components.get("transform"))
        if isinstance(node.components, dict) and isinstance(node.components.get("transform"), dict)
        else None
    )
    components = project_entity_to_node_components(entity)
    if binding_created_now and _has_explicit_position(entity) is False:
        components["transform"]["position"] = _grid_slot(scene)
    identity = components.setdefault("identity", {})
    # The film plan's canonical stable identity is the WorldEntity id.  The
    # binding is not merely decorative metadata: both must always agree.
    identity["stable_id"] = str(entity.id)
    identity["world_entity_id"] = str(entity.id)
    if previous_transform:
        explicit = _explicit_transform_keys(entity)
        merged = dict(previous_transform)
        for key, value in (components.get("transform") or {}).items():
            if key in explicit or key not in merged:
                merged[key] = copy.deepcopy(value)
        components["transform"] = merged
    node.components = components
    node.name = entity.canonical_name
    node.asset = world_asset.scene_asset if world_asset is not None else None
    if not node.node_type:
        node.node_type = "object"
    node.save()

    binding.scene = scene
    binding.node = node
    binding.world_entity = entity
    binding.world_asset = world_asset
    binding.binding_type = (
        "prop" if entity.kind == "prop" else "audio" if entity.kind == "sound" else "instance"
    )
    binding.locked_fields = list(identity.get("locked_fields", []))
    binding.save()
    return node, binding


def _scene_bindings(scene):
    return list(
        SceneBinding.objects.filter(scene=scene)
        .select_related("node", "node__asset", "node__asset__scene", "world_entity")
        .order_by("created_at", "id")
    )


def _validate_scene_bindings(scene, bindings, *, project, user):
    """Reject scene graphs that disagree with the canonical world.

    Every binding used by the shot must point at a node of the same scene and
    an entity of the same project, the node identity must agree with the
    binding, and any node asset must be an owned asset of that same entity.
    """
    for binding in bindings:
        node = binding.node
        entity = binding.world_entity
        if node is None or entity is None:
            raise ValueError("scene binding is missing its node or world entity")
        if node.scene_id != scene.id or entity.project_id != project.id:
            raise ValueError("scene contains a cross-project or cross-scene binding")

        components = node.components if isinstance(node.components, dict) else {}
        identity = components.get("identity")
        if not isinstance(identity, dict):
            raise ValueError("scene binding node has no canonical identity")
        if identity.get("stable_id") != str(entity.id):
            raise ValueError("scene binding node stable_id does not match its world entity")
        if identity.get("world_entity_id") != str(entity.id):
            raise ValueError(
                "scene binding node world_entity_id does not match its world entity"
            )

        if binding.world_asset_id:
            bound_asset = _asset_from_reference(
                str(binding.world_asset_id),
                project=project,
                entity=entity,
                user=user,
            )
            if bound_asset.world_entity_id != binding.world_entity_id:
                raise ValueError("scene binding asset belongs to a different entity")

        if node.asset_id:
            scene_asset = node.asset
            if scene_asset is None:
                raise ValueError("scene binding node asset no longer exists")
            if scene_asset.user_id != user.id:
                raise ValueError("scene node asset is not owned by the project user")
            if scene_asset.scene is not None and scene_asset.scene.user_id != user.id:
                raise ValueError("scene node asset library is not owned by the project user")
            linked = WorldAsset.objects.filter(
                project=project,
                world_entity=entity,
                scene_asset=scene_asset,
            ).exists()
            if not linked:
                raise ValueError(
                    "scene node asset is not linked to the bound world entity"
                )


def _resolve_timeline_target(target, bindings):
    folded = target.casefold()
    matches = []
    for binding in bindings:
        node = binding.node
        entity = binding.world_entity
        identifiers = {
            str(node.id).casefold(),
            str(entity.id).casefold(),
            node.name.casefold(),
            entity.canonical_name.casefold(),
        }
        if folded in identifiers:
            matches.append(binding)
    if len(matches) != 1:
        raise ValueError(f"timeline target must resolve to exactly one scene binding: {target!r}")
    binding = matches[0]
    node = binding.node
    entity = binding.world_entity
    if node.scene_id != binding.scene_id or entity.project_id is None:
        raise ValueError("timeline target has an inconsistent scene/entity binding")
    identity = (node.components or {}).get("identity", {})
    if identity.get("stable_id") != str(entity.id):
        raise ValueError("timeline target stable_id does not match its world entity")
    if identity.get("world_entity_id") != str(entity.id):
        raise ValueError("timeline target world_entity_id does not match its binding")
    return binding


def _timeline_action_signature(action, node_id):
    """Identify an already-applied plan action without relying on keyframe order."""
    params = action.get("params") if isinstance(action, dict) else {}
    return (
        float(action.get("time")),
        str(action.get("action")),
        str(action.get("target")),
        str(node_id),
        json.dumps(params, sort_keys=True, separators=(",", ":"), default=str),
    )


def _keyframe_signature(keyframe):
    if not isinstance(keyframe, dict):
        return None
    try:
        return _timeline_action_signature(keyframe, keyframe.get("node_id"))
    except (TypeError, ValueError):
        return None


def _apply_timeline_actions(scene, actions, bindings):
    timeline = entity_system.normalize_timeline(
        (scene.settings or {}).get("timeline", {})
    )
    keyframes = list(timeline.get("keyframes", []))
    existing_signatures = {
        signature for signature in map(_keyframe_signature, keyframes) if signature
    }
    continuity_ids = []
    for action in actions:
        binding = _resolve_timeline_target(action["target"], bindings)
        node = binding.node
        signature = _timeline_action_signature(action, node.id)
        if signature in existing_signatures:
            continuity_ids.append(str(binding.world_entity_id))
            continue
        existing_signatures.add(signature)
        components, definition = entity_system.apply_action_to_components(
            node.components or {}, action["action"], params=action["params"]
        )
        if definition is None:  # Defence in depth; validation normally catches this.
            raise ValueError(f"unsupported timeline action: {action['action']}")
        identity = components.setdefault("identity", {})
        identity["stable_id"] = str(binding.world_entity_id)
        identity["world_entity_id"] = str(binding.world_entity_id)
        node.components = components
        node.save(update_fields=["components", "updated_at"])
        keyframes.append(
            {
                "time": action["time"],
                "action": action["action"],
                "target": action["target"],
                "node_id": str(node.id),
                "params": copy.deepcopy(action["params"]),
                "transform": copy.deepcopy(components.get("transform", {})),
                "pose": copy.deepcopy(components.get("animation", {}).get("pose", {})),
                "physics": copy.deepcopy(components.get("physics", {})),
            }
        )
        continuity_ids.append(str(binding.world_entity_id))
    timeline["keyframes"] = keyframes
    timeline = entity_system.normalize_timeline(timeline)
    settings_data = dict(scene.settings or {})
    settings_data["timeline"] = timeline
    scene.settings = settings_data
    scene.save(update_fields=["settings", "updated_at"])
    return timeline, continuity_ids


def _carry_over_entity_ids(project, shot, current_ids):
    """Keep the entities earlier shots established in the continuity context.

    Editing one character must not drop the other characters a previous shot
    introduced, so the ids carried by the earlier shots' continuity snapshots
    are merged with the ids this plan touches.  The helper keeps the hard
    bounds (at most ``MAX_ENTITY_SNAPSHOTS`` entities and five recent shots).
    """
    ids = [entity_id for entity_id in current_ids if entity_id]
    if shot is None:
        return ids

    prior_shots = (
        FilmShot.objects.filter(project=project)
        .filter(
            Q(sequence__order__lt=shot.sequence.order)
            | Q(sequence_id=shot.sequence_id, order__lt=shot.order)
        )
        .order_by("-sequence__order", "-order", "-created_at", "-id")[:MAX_RECENT_SHOTS]
    )
    for prior in prior_shots:
        snapshot = prior.continuity_snapshot
        if not isinstance(snapshot, dict):
            continue
        entities = snapshot.get("entities")
        if not isinstance(entities, list):
            continue
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            entity_id = entity.get("id")
            if isinstance(entity_id, str) and entity_id and entity_id not in ids:
                ids.append(entity_id)
    return ids


def apply_plan(plan, *, project, shot, user, source="prompt", message=None):
    """Validate and atomically apply a structured plan to one owned shot."""
    clean = validate_plan(plan)
    allowed_sources = {
        choice[0] for choice in WorldEntityStateRevision.SOURCE_CHOICES
    }
    if source not in allowed_sources:
        raise ValueError(f"unsupported revision source: {source!r}")
    if message is not None:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("shot message must be a non-empty string")
        message = message.strip()
    # Cheap ownership checks happen before opening the write transaction.  The
    # same invariants are checked again on locked rows below.
    _ownership_and_scene_read_only(project, shot, user)

    with transaction.atomic():
        project = FilmProject.objects.select_for_update().get(id=project.id)
        shot = (
            FilmShot.objects.select_for_update()
            .select_related("sequence", "scene")
            .get(id=shot.id)
        )
        _ownership_and_scene_read_only(project, shot, user)
        scene = _ownership_and_scene(project, shot, user, clean["scene_updates"])

        # The whole scene graph has to agree with the canonical world before
        # anything is written, not only the bindings a plan happens to touch.
        _validate_scene_bindings(
            scene, _scene_bindings(scene), project=project, user=user
        )

        settings_data = dict(scene.settings or {})
        if not isinstance(scene.settings, dict):
            raise ValueError("scene settings must be an object")
        updates = clean["scene_updates"]
        if "name" in updates:
            scene.name = updates["name"]
        if "environment" in updates:
            current = settings_data.get("environment", {})
            if not isinstance(current, dict):
                raise ValueError("scene environment must be an object")
            settings_data["environment"] = {
                **current,
                **copy.deepcopy(updates["environment"]),
            }
        current_camera = settings_data.get("camera", {})
        if not isinstance(current_camera, dict):
            raise ValueError("scene camera must be an object")
        camera = {**copy.deepcopy(_DEFAULT_CAMERA), **current_camera}
        if "camera" in updates:
            camera.update(copy.deepcopy(updates["camera"]))
        if camera["far"] <= camera["near"]:
            raise ValueError("scene camera far plane must be greater than near plane")
        settings_data["camera"] = camera
        settings_data["timeline"] = entity_system.normalize_timeline(
            settings_data.get("timeline", {})
        )
        scene.settings = settings_data
        scene.save()

        notes = copy.deepcopy(clean["notes"])
        updated_entity_ids = []
        for spec in clean["entities"]:
            locks = list(spec.get("locked_fields", []))
            entity, created = ensure_world_entity(
                project,
                name=spec["name"],
                kind=spec["kind"],
                defaults={
                    "state": {
                        "identity": {"name": spec["name"], "locked_fields": locks}
                    },
                    "components": {
                        "identity": {
                            "label": spec["name"],
                            "locked_fields": locks,
                        }
                    },
                    "identity_lock": locks,
                },
                source=source,
            )
            if not created and entity.kind != spec["kind"]:
                raise ValueError("plan kind does not match the canonical world entity")
            _validate_patch_assets(
                spec["state_patch"], project=project, entity=entity, user=user
            )
            apply_world_entity_patch(
                entity,
                spec["state_patch"],
                source=source,
                shot=shot,
                actor_user=user,
            )
            entity.refresh_from_db()
            _upsert_entity_node(scene, entity, project=project, user=user, notes=notes)
            entity_id = str(entity.id)
            if entity_id not in updated_entity_ids:
                updated_entity_ids.append(entity_id)

        bindings = _scene_bindings(scene)
        _validate_scene_bindings(scene, bindings, project=project, user=user)
        timeline, action_entity_ids = _apply_timeline_actions(
            scene, clean["timeline_actions"], bindings
        )
        # The shot must stay playable on its own: its duration always mirrors
        # the applied timeline.  normalize_timeline supplies a valid default
        # duration even when the plan brings no scene timeline of its own, so
        # the assignment is unconditional.
        shot.duration_sec = float(timeline["duration"])

        # Synchronize shot duration with the normalized timeline
        shot.duration_sec = float(timeline["duration"])

        continuity_ids = updated_entity_ids + [
            entity_id
            for entity_id in action_entity_ids
            if entity_id not in updated_entity_ids
        ]
        continuity_ids = _carry_over_entity_ids(project, shot, continuity_ids)
        continuity = build_continuity_snapshot(
            project,
            shot=shot,
            entity_ids=continuity_ids or None,
            last_n_shots=5,
        )
        shot.continuity_snapshot = continuity
        shot.scene = scene
        update_fields = ["scene", "continuity_snapshot", "updated_at", "duration_sec"]
        if message is not None:
            shot.prompt = message
            shot.summary = message
            shot.status = "ready"
            update_fields.extend(["prompt", "summary", "status"])
        shot.save(update_fields=update_fields)

        from .scene_views import _serialize_scene

        scene_payload = _serialize_scene(scene, include_children=True)
        return {
            "scene": scene_payload,
            "timeline": timeline,
            "camera": copy.deepcopy(scene.settings.get("camera", _DEFAULT_CAMERA)),
            "continuity": continuity,
            "updated_entity_ids": updated_entity_ids,
            "notes": notes,
            "suggestions": copy.deepcopy(clean.get("suggestions") or []),
        }


def _ownership_and_scene_read_only(project, shot, user):
    if getattr(project, "user_id", None) != getattr(user, "id", None):
        raise ValueError("user does not own the film project")
    if getattr(shot, "project_id", None) != getattr(project, "id", None):
        raise ValueError("shot belongs to a different film project")
    sequence = getattr(shot, "sequence", None)
    if sequence is None or sequence.project_id != project.id:
        raise ValueError("shot sequence belongs to a different film project")
    scene = getattr(shot, "scene", None)
    if scene is not None and scene.user_id != getattr(user, "id", None):
        raise ValueError("shot scene is not owned by the project user")
