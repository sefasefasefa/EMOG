"""Procedural visual representation for canonical Film world entities.

A Film entity is a canonical ``WorldEntity``; it has no ``EntityClass`` and
no model file. This module turns its canonical state into box primitives so
the Studio viewport can draw it, and records the result as a real
``SceneAsset`` / ``WorldAsset`` pair.

The generated representation is a *stand-in*. It is bound to the scene node
and to the scene binding, but it is never written into
``entity.state["model"]["primary_asset_id"]``: that field keeps meaning the
user/AI provided primary asset.
"""

import logging

from . import entity_system
from .models import WorldAsset

logger = logging.getLogger(__name__)

# Canonical color names -> RGBA 0..1. The names match the canonical values
# produced by ``film_planner._COLORS`` ("kirmizi" -> "red").
COLOR_NAMES = {
    "red": [0.85, 0.15, 0.15, 1.0],
    "blue": [0.20, 0.35, 0.85, 1.0],
    "green": [0.20, 0.70, 0.30, 1.0],
    "yellow": [0.95, 0.80, 0.15, 1.0],
    "black": [0.08, 0.08, 0.08, 1.0],
    "white": [0.92, 0.92, 0.92, 1.0],
    "purple": [0.55, 0.25, 0.75, 1.0],
    "orange": [0.95, 0.50, 0.15, 1.0],
    "pink": [0.95, 0.55, 0.70, 1.0],
    "gray": [0.55, 0.55, 0.58, 1.0],
}

DEFAULT_SKIN = [0.86, 0.76, 0.68, 1.0]
DEFAULT_OUTFIT = [0.35, 0.42, 0.62, 1.0]
DEFAULT_PROP = [0.70, 0.70, 0.75, 1.0]
DEFAULT_SET = [0.30, 0.33, 0.36, 1.0]

NON_VISUAL_KINDS = {"sound", "image"}

_OUTFIT_KEYS = (
    "tshirt",
    "shirt",
    "coat",
    "jacket",
    "dress",
    "skirt",
    "pants",
    "shoes",
    "hat",
    "accessories",
)


def _canonical_color_name(name):
    """Map a color word to a key of ``COLOR_NAMES`` ("" when unknown)."""
    key = str(name or "").strip().casefold()
    if not key:
        return ""
    if key in COLOR_NAMES:
        return key
    from . import film_planner  # deferred: film_planner imports film_visual
    return film_planner.canonical_color_name(key)


def _resolve_color(value):
    if isinstance(value, dict):
        value = value.get("color")
    if isinstance(value, (list, tuple)) and len(value) in (3, 4):
        return entity_system.normalize_gltf_color(value)
    if isinstance(value, str):
        key = _canonical_color_name(value)
        if key in COLOR_NAMES:
            return list(COLOR_NAMES[key])
    return None


def resolve_entity_colors(entity):
    """Return (outfit_color, skin_color) as RGBA 0..1."""
    state = entity.state if isinstance(entity.state, dict) else {}
    appearance = state.get("appearance")
    appearance = appearance if isinstance(appearance, dict) else {}
    render = state.get("render")
    render = render if isinstance(render, dict) else {}
    render_material = render.get("material")
    render_material = render_material if isinstance(render_material, dict) else {}

    sources = [render_material.get("color")]
    outfit = appearance.get("outfit")
    if isinstance(outfit, dict):
        sources.extend(outfit[key] for key in _OUTFIT_KEYS if key in outfit)
    colors = appearance.get("colors")
    if isinstance(colors, dict):
        sources.extend(colors[key] for key in sorted(colors))
    appearance_material = appearance.get("material")
    if isinstance(appearance_material, dict):
        sources.append(appearance_material.get("color"))

    outfit_color = next(
        (color for color in (_resolve_color(value) for value in sources) if color is not None),
        None,
    )
    if outfit_color is None:
        if entity.kind == "character":
            outfit_color = DEFAULT_OUTFIT
        elif entity.kind == "set":
            outfit_color = DEFAULT_SET
        else:
            outfit_color = DEFAULT_PROP

    skin_color = _resolve_color(appearance.get("skin")) or DEFAULT_SKIN
    return list(outfit_color), list(skin_color)


def build_entity_boxes(entity):
    """Return box primitives for the entity; [] when it has no visual form."""
    if entity.kind in NON_VISUAL_KINDS:
        return []
    outfit, skin = resolve_entity_colors(entity)
    if entity.kind == "character":
        # Default procedural mannequin dimensions: deliberately fixed, and
        # replaced by the user's real asset when one is bound to the entity.
        specifications = (
            ("head", [0.0, 1.70, 0.0], [0.22, 0.24, 0.22], skin),
            ("torso", [0.0, 1.20, 0.0], [0.34, 0.28, 0.20], outfit),
            ("hips", [0.0, 0.92, 0.0], [0.32, 0.16, 0.20], outfit),
            ("arm_l", [-0.27, 1.20, 0.0], [0.10, 0.45, 0.10], outfit),
            ("arm_r", [0.27, 1.20, 0.0], [0.10, 0.45, 0.10], outfit),
            ("leg_l", [-0.09, 0.40, 0.0], [0.12, 0.80, 0.12], outfit),
            ("leg_r", [0.09, 0.40, 0.0], [0.12, 0.80, 0.12], outfit),
        )
        return [
            {"name": name, "center": center, "size": size, "color": color}
            for name, center, size, color in specifications
        ]
    if entity.kind in {"prop", "vehicle", "other"}:
        return [{
            "name": entity.kind,
            "center": [0.0, 0.30, 0.0],
            "size": [0.6, 0.6, 0.6],
            "color": outfit,
        }]
    if entity.kind == "set":
        return [{
            "name": "set",
            "center": [0.0, 0.10, 0.0],
            "size": [4.0, 0.2, 4.0],
            "color": outfit,
        }]
    return []


def build_entity_gltf(entity):
    """Return a glTF dict for the entity, or None when it has no visual form."""
    boxes = build_entity_boxes(entity)
    if not boxes:
        return None
    return entity_system.build_boxes_gltf(boxes, name=entity.canonical_name)


def ensure_entity_representation(entity, scene, project, user, notes=None):
    """Return the stand-in WorldAsset for the entity, or None.

    Returns the entity's existing generated stand-in when it already has
    one, otherwise creates the SceneAsset + WorldAsset pair. Returns None
    when the entity already has a primary asset, has no visual form, or
    the representation cannot be written. Never raises for a write failure;
    a supplied notes list makes that failure visible to the caller.
    """
    state = entity.state if isinstance(entity.state, dict) else {}
    model = state.get("model")
    model = model if isinstance(model, dict) else {}
    if model.get("primary_asset_id") or entity.kind in NON_VISUAL_KINDS:
        return None

    existing = (
        WorldAsset.objects.filter(
            world_entity=entity,
            source="generated",
            scene_asset__isnull=False,
        )
        .order_by("created_at", "id")
        .first()
    )
    if existing is not None:
        return existing

    gltf = build_entity_gltf(entity)
    if gltf is None:
        return None
    try:
        scene_asset = entity_system.write_gltf_asset(
            gltf,
            user=user,
            scene=scene,
            base_name=entity.canonical_name,
        )
        scene_asset.metadata = {
            **(scene_asset.metadata or {}),
            "placeholder": True,
            "generator": "film_visual",
        }
        scene_asset.save(update_fields=["metadata", "updated_at"])
        return WorldAsset.objects.create(
            project=project,
            world_entity=entity,
            scene_asset=scene_asset,
            name=entity.canonical_name,
            kind="3d_model",
            source="generated",
            status="ready",
            analysis={"placeholder": True, "generator": "film_visual"},
        )
    except Exception:
        logger.warning(
            "Could not create a visual representation for %s",
            getattr(entity, "canonical_name", "Film entity"),
            exc_info=True,
        )
        if notes is not None:
            notes.append(
                f"{entity.canonical_name} için görsel temsil yazılamadı; "
                "planın kalanı uygulandı."
            )
        return None
