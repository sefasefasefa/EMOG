"""Strict, deterministic describe/edit plans for the canonical film world.

A plan is data, never model prose.  Validation is deliberately performed both
here and in :func:`apply_plan`, and all application writes share one database
transaction so a rejected plan cannot leave a partially edited scene behind.
"""

import copy
import math
import re
from uuid import UUID

from django.db import transaction

from . import entity_system
from .film_world import (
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
)


_JSON = {}
_STRING_LIST = {"type": "array", "items": {"type": "string", "minLength": 1}}
_VEC3 = {
    "type": "array",
    "minItems": 3,
    "maxItems": 3,
    "items": {"type": "number"},
}
_COLOR = {
    "anyOf": [
        {"type": ["string", "null"]},
        {
            "type": "array",
            "minItems": 3,
            "maxItems": 4,
            "items": {"type": "number"},
        },
    ]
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
        "asset_id": {"type": ["string", "null"]},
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
                "face": _JSON,
                "body_proportions": _JSON,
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
                        key: _JSON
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
                "hair": _JSON,
                "skin": _JSON,
                "material": _JSON,
                "accessories": _JSON,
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
                "rig": {"type": ["string", "null"]},
                "pose": {"type": "object", "additionalProperties": {"type": "object"}},
                "bones": {"type": ["array", "object"]},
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
                "active": {"type": ["string", "null"]},
                "active_action": {"type": ["string", "null"]},
                "pose": {"type": "object", "additionalProperties": {"type": "object"}},
                "keyframes": {"type": "array", "items": {"type": "object"}},
                "last_duration": {"type": "number", "minimum": 0},
            },
        },
        "physics": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "enabled": {"type": "boolean"},
                "body": {"type": ["string", "null"]},
                "mass": {"type": ["number", "null"], "minimum": 0},
                "collider": {"type": ["string", "null"]},
                "constraints": {"type": "array", "items": {"type": "object"}},
                "gravity": _VEC3,
                "damping": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "velocity": _VEC3,
                "angular_velocity": _VEC3,
                "last_impulse": {
                    "type": ["object", "null"],
                    "additionalProperties": False,
                    "properties": {
                        "enabled": {"type": "boolean"},
                        "force": _VEC3,
                        "torque": _VEC3,
                        "duration": {"type": "number", "minimum": 0},
                    },
                },
            },
        },
        "render": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "visible": {"type": "boolean"},
                "material": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "color": _COLOR,
                        "metalness": {"type": "number", "minimum": 0, "maximum": 1},
                        "roughness": {"type": "number", "minimum": 0, "maximum": 1},
                        "texture_asset_id": {"type": ["string", "null"]},
                    },
                },
            },
        },
    },
}

_TIMELINE_PARAMS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "enabled": {"type": "boolean"},
        "force": _VEC3,
        "torque": _VEC3,
        "duration": {"type": "number", "minimum": 0},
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
    for alternative in schema.get("anyOf", []):
        try:
            _manual_schema_validate(value, alternative, path)
        except ValueError:
            continue
        else:
            return
    if "anyOf" in schema:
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


def _fallback_name(message, snapshot, has_recognized_edit):
    folded = message.casefold()
    matches = []
    for index, name in enumerate(_snapshot_entity_names(snapshot)):
        position = folded.find(name.casefold())
        if position >= 0:
            matches.append((position, index, name))
    if matches:
        return min(matches)[2]

    # A lone existing entity is the deterministic target of a context-free edit.
    names = _snapshot_entity_names(snapshot)
    if has_recognized_edit and len(names) == 1:
        return names[0]

    match = re.match(r"^\s*([A-ZÇĞİÖŞÜ][\wÇĞİÖŞÜçğıöşü-]*)", message)
    return match.group(1) if match else None


def _quoted_text(message):
    match = re.search(
        r'"([^"\n]+)"|“([^”\n]+)”|\'([^\'\n]+)\'|«([^»\n]+)»',
        message,
    )
    if not match:
        return None
    return next((group.strip() for group in match.groups() if group), None)


def build_fallback_plan(message, snapshot, shot):
    """Build a small offline plan for common name/color/phone instructions."""
    del shot  # The fallback intentionally needs no database or external service.
    if not isinstance(message, str):
        raise ValueError("message must be a string")
    if not isinstance(snapshot, dict):
        raise ValueError("snapshot must be an object")

    folded = message.casefold()
    color_matches = []
    for token, canonical in _COLORS.items():
        match = re.search(
            rf"(?<!\w){re.escape(token.casefold())}(?!\w)", folded
        )
        if match:
            color_matches.append((match.start(), canonical))
    color = min(color_matches)[1] if color_matches else None

    phone_context = any(token in folded for token in ("telefon", "phone"))
    phone_open = phone_context and any(
        token in folded
        for token in (
            "aç",
            "ac ",
            "açık",
            "acik",
            "açıyor",
            "aciyor",
            "open",
            "turn on",
            "is on",
        )
    )
    screen_text = _quoted_text(message) if phone_context else None
    if phone_context and screen_text is None:
        text_match = re.search(
            r"ekranda\s+(.+?)\s+(?:yazıyor|yaziyor|yazar)\b",
            message,
            flags=re.IGNORECASE,
        )
        if text_match:
            screen_text = text_match.group(1).strip()

    screen = {}
    if screen_text or "mesaj" in folded or "message" in folded:
        screen["app"] = "messages"
    if "anne" in folded:
        screen["from"] = "Anne"
    if screen_text:
        screen["text"] = screen_text

    patch = {}
    if color:
        patch["appearance"] = {"outfit": {"tshirt": color}}
    if phone_open or screen:
        phone = {}
        if phone_open:
            phone["state"] = "on"
        if screen:
            phone["screen"] = screen
        patch["props"] = {"phone_01": phone}

    name = _fallback_name(message, snapshot, bool(patch))
    entities = []
    if name:
        entities.append(
            {"name": name, "kind": "character", "state_patch": patch}
        )
    return validate_plan(
        {
            "entities": entities,
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
        }
    )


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
    model = patch.get("model", {})
    _asset_from_reference(
        model.get("primary_asset_id"), project=project, entity=entity, user=user
    )
    for reference in model.get("source_assets", []):
        _asset_from_reference(reference, project=project, entity=entity, user=user)


def _upsert_entity_node(scene, entity, *, project, user):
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
        node = SceneNode(scene=scene, name=entity.canonical_name, node_type="object")
        binding = SceneBinding(scene=scene, node=node, world_entity=entity)
    else:
        node = SceneNode.objects.select_for_update().get(id=binding.node_id)
        if node.scene_id != scene.id:
            raise ValueError("scene binding node belongs to a different scene")
        if world_asset is None and binding.world_asset_id:
            world_asset = _asset_from_reference(
                str(binding.world_asset_id), project=project, entity=entity, user=user
            )

    if world_asset is not None and world_asset.world_entity_id is None:
        world_asset.world_entity = entity
        world_asset.save(update_fields=["world_entity", "updated_at"])

    components = project_entity_to_node_components(entity)
    identity = components.setdefault("identity", {})
    # The film plan's canonical stable identity is the WorldEntity id.  The
    # binding is not merely decorative metadata: both must always agree.
    identity["stable_id"] = str(entity.id)
    identity["world_entity_id"] = str(entity.id)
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
        .select_related("node", "world_entity")
        .order_by("created_at", "id")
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
    if identity.get("world_entity_id", str(entity.id)) != str(entity.id):
        raise ValueError("timeline target world_entity_id does not match its binding")
    return binding


def _apply_timeline_actions(scene, actions, bindings):
    timeline = entity_system.normalize_timeline(
        (scene.settings or {}).get("timeline", {})
    )
    keyframes = list(timeline.get("keyframes", []))
    continuity_ids = []
    for action in actions:
        binding = _resolve_timeline_target(action["target"], bindings)
        node = binding.node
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


def apply_plan(plan, *, project, shot, user):
    """Validate and atomically apply a structured plan to one owned shot."""
    clean = validate_plan(plan)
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
                source="prompt",
            )
            if not created and entity.kind != spec["kind"]:
                raise ValueError("plan kind does not match the canonical world entity")
            _validate_patch_assets(
                spec["state_patch"], project=project, entity=entity, user=user
            )
            apply_world_entity_patch(
                entity,
                spec["state_patch"],
                source="prompt",
                shot=shot,
                actor_user=user,
            )
            entity.refresh_from_db()
            _upsert_entity_node(scene, entity, project=project, user=user)
            entity_id = str(entity.id)
            if entity_id not in updated_entity_ids:
                updated_entity_ids.append(entity_id)

        bindings = _scene_bindings(scene)
        for binding in bindings:
            if binding.node.scene_id != scene.id or binding.world_entity.project_id != project.id:
                raise ValueError("scene contains a cross-project or cross-scene binding")
            if binding.world_asset_id:
                bound_asset = _asset_from_reference(
                    str(binding.world_asset_id),
                    project=project,
                    entity=binding.world_entity,
                    user=user,
                )
                if bound_asset.world_entity_id != binding.world_entity_id:
                    raise ValueError("scene binding asset belongs to a different entity")
        timeline, action_entity_ids = _apply_timeline_actions(
            scene, clean["timeline_actions"], bindings
        )

        continuity_ids = updated_entity_ids + [
            entity_id
            for entity_id in action_entity_ids
            if entity_id not in updated_entity_ids
        ]
        continuity = build_continuity_snapshot(
            project,
            shot=shot,
            entity_ids=continuity_ids or None,
            last_n_shots=5,
        )
        shot.continuity_snapshot = continuity
        shot.scene = scene
        shot.save(update_fields=["scene", "continuity_snapshot", "updated_at"])

        from .scene_views import _serialize_scene

        scene_payload = _serialize_scene(scene, include_children=True)
        return {
            "scene": scene_payload,
            "timeline": timeline,
            "camera": copy.deepcopy(scene.settings.get("camera", _DEFAULT_CAMERA)),
            "continuity": continuity,
            "updated_entity_ids": updated_entity_ids,
            "notes": copy.deepcopy(clean["notes"]),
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
