"""Canonical film-world helpers.

The functions in this module are the only supported write path for canonical
``WorldEntity`` state.  They intentionally accept structured state patches
(never free-form model prose), preserve identity locks, and keep continuity
context bounded so prompt size does not grow with the whole film.
"""

import copy
import hashlib
import json
import uuid

from django.db import transaction
from django.db.models import Q
from django.utils.text import slugify

from .entity_system import normalize_animation, normalize_physics
from .models import FilmShot, WorldEntity, WorldEntityStateRevision


# Identity fields that must never be rewritten by planner/asset conversion.
LOCKED_IDENTITY_KEYS = {"face", "body_proportions", "voice_id"}

# Hard caps: callers can ask for a larger window, but continuity context stays
# bounded.  Entity snapshots are capped for the same reason.
MAX_RECENT_SHOTS = 25
MAX_ENTITY_SNAPSHOTS = 50

DEFAULT_TRANSFORM = {
    "position": [0.0, 0.0, 0.0],
    "rotation": [0.0, 0.0, 0.0],
    "scale": [1.0, 1.0, 1.0],
}


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _lock_values(value):
    if isinstance(value, str):
        return {value} if value else set()
    if isinstance(value, (list, tuple, set)):
        return {str(item) for item in value if item}
    return set()


def _identity_lock_keys(entity, state=None):
    """Return the union of all canonical identity-lock representations.

    Locks are stored in ``WorldEntity.identity_lock``, in state identity, and
    in canonical ``entity.components['identity']['locked_fields']`` (populated
    by ``entity_system.default_components_for_class``).  All three sources are
    authoritative and must be preserved.
    """
    state = _as_dict(state if state is not None else entity.state)
    identity = _as_dict(state.get("identity"))
    components = _as_dict(getattr(entity, "components", None))
    component_identity = _as_dict(components.get("identity"))
    return (
        _lock_values(getattr(entity, "identity_lock", None))
        | _lock_values(identity.get("locked_fields"))
        | _lock_values(component_identity.get("locked_fields"))
    )


def _deep_merge(base, patch):
    """Recursively merge ``patch`` into ``base`` without mutating either."""
    result = copy.deepcopy(base) if isinstance(base, dict) else {}
    if not isinstance(patch, dict):
        return result
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _sanitize_patch(patch, locked_identity_keys):
    """Validate a structured patch and remove changes to locked identity."""
    if not isinstance(patch, dict):
        raise ValueError("world entity patch must be a JSON object")

    clean = copy.deepcopy(patch)

    # Lock configuration itself is not part of a state patch.  Otherwise a
    # caller could remove a lock and rewrite the protected field in one step.
    clean.pop("identity_lock", None)

    if "identity" not in clean:
        return clean

    identity_patch = clean["identity"]
    if not isinstance(identity_patch, dict):
        raise ValueError("patch['identity'] must be a JSON object")

    identity_patch = copy.deepcopy(identity_patch)
    identity_patch.pop("locked_fields", None)
    for key in locked_identity_keys:
        identity_patch.pop(key, None)

    if identity_patch:
        clean["identity"] = identity_patch
    else:
        clean.pop("identity", None)
    return clean


def _valid_uuid_list(values):
    if values is None:
        return None
    if isinstance(values, (str, uuid.UUID)):
        values = [values]
    result = []
    for value in values:
        try:
            parsed = uuid.UUID(str(value))
        except (AttributeError, TypeError, ValueError):
            continue
        if parsed not in result:
            result.append(parsed)
    return result


def _canonical_digest(payload):
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _shot_entity_state_digest(shot):
    """Digest the latest entity snapshots recorded for one shot."""
    by_entity = {}
    revisions = sorted(
        shot.entity_state_revisions.all(),
        key=lambda revision: (revision.created_at, str(revision.id)),
    )
    for revision in revisions:
        snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
        by_entity[str(revision.world_entity_id)] = copy.deepcopy(snapshot)
    return _canonical_digest(by_entity)


def _entity_snapshot(entity):
    state = copy.deepcopy(_as_dict(entity.state))
    return {
        "id": str(entity.id),
        "name": entity.canonical_name,
        "kind": entity.kind,
        "identity_lock": sorted(_identity_lock_keys(entity, state)),
        "state": state,
    }


def ensure_world_entity(project, *, name, kind, defaults=None, source=None):
    """Resolve a canonical entity by name/slug or create it.

    Returns ``(entity, created)``.  Existing entities are never re-created and
    their state is never overwritten by ``defaults``.
    """
    canonical_name = str(name or "").strip()
    if not canonical_name:
        raise ValueError("world entity name is required")

    entity_kind = str(kind or "other").strip().lower()
    if entity_kind not in {choice[0] for choice in WorldEntity.KIND_CHOICES}:
        raise ValueError(f"unsupported world entity kind: {kind!r}")

    defaults = copy.deepcopy(defaults) if isinstance(defaults, dict) else {}
    slug = slugify(canonical_name, allow_unicode=True)
    if not slug:
        slug = "entity-" + hashlib.sha1(
            canonical_name.encode("utf-8")
        ).hexdigest()[:8]

    existing = (
        WorldEntity.objects.filter(project=project)
        .filter(Q(canonical_name__iexact=canonical_name) | Q(slug__iexact=slug))
        .order_by("created_at", "id")
        .first()
    )
    if existing is not None:
        return existing, False

    state = copy.deepcopy(_as_dict(defaults.get("state")))
    identity = copy.deepcopy(_as_dict(state.get("identity")))
    components = copy.deepcopy(_as_dict(defaults.get("components")))
    component_identity = copy.deepcopy(_as_dict(components.get("identity")))

    explicit_locks = _lock_values(defaults.get("identity_lock"))
    state_locks = _lock_values(identity.get("locked_fields"))
    component_locks = _lock_values(component_identity.get("locked_fields"))
    locks = explicit_locks | state_locks | component_locks
    if locks:
        identity["locked_fields"] = sorted(locks)
        state["identity"] = identity
        if "identity" in components:
            component_identity["locked_fields"] = sorted(locks)
            components["identity"] = component_identity

    created_from = {
        "name": canonical_name,
        "kind": entity_kind,
    }
    if source:
        created_from["source"] = str(source)

    entity = WorldEntity.objects.create(
        project=project,
        canonical_name=canonical_name,
        slug=slug,
        kind=entity_kind,
        components=components,
        state=state,
        identity_lock=sorted(locks),
        created_from=created_from,
    )
    return entity, True


@transaction.atomic
def apply_world_entity_patch(entity, patch, *, source, shot=None, actor_user=None):
    """Apply a structured state patch and record an immutable revision.

    Locked identity keys from ``WorldEntity.identity_lock``,
    ``state['identity']['locked_fields']``, and canonical
    ``components['identity']['locked_fields']`` are ignored, as are the
    built-in canonical identity keys.  The revision stores the sanitized patch
    and a full post-patch snapshot.
    """
    if shot is not None and shot.project_id != entity.project_id:
        raise ValueError("shot belongs to a different film project")

    state = copy.deepcopy(_as_dict(entity.state))
    locked = _identity_lock_keys(entity, state) | set(LOCKED_IDENTITY_KEYS)
    clean_patch = _sanitize_patch(patch, locked)
    new_state = _deep_merge(state, clean_patch)

    entity.state = new_state
    entity.save(update_fields=["state", "updated_at"])

    return WorldEntityStateRevision.objects.create(
        world_entity=entity,
        scene=shot.scene if shot is not None else None,
        shot=shot,
        source=source or "system",
        patch=clean_patch,
        snapshot=copy.deepcopy(new_state),
        actor_user=actor_user,
    )


def build_continuity_snapshot(project, shot=None, entity_ids=None, last_n_shots=5):
    """Build a bounded, read-only continuity payload for planner prompts.

    Includes snapshots for selected project entities (or the most recently
    updated entities) plus summaries for the latest shots up to and including
    ``shot``.  This function performs no database writes.
    """
    if shot is not None and shot.project_id != project.id:
        raise ValueError("shot belongs to a different film project")

    try:
        limit = int(last_n_shots)
    except (TypeError, ValueError):
        limit = 5
    limit = max(0, min(limit, MAX_RECENT_SHOTS))

    shots_qs = FilmShot.objects.filter(project=project)
    if shot is not None:
        # Shot order is per-sequence; use sequence order as the outer sort so
        # continuity never pulls shots from a later sequence.
        shots_qs = shots_qs.filter(
            Q(sequence__order__lt=shot.sequence.order)
            | Q(sequence_id=shot.sequence_id, order__lte=shot.order)
        )
    recent_shots = list(
        shots_qs.order_by("-sequence__order", "-order", "-created_at", "-id")
        .prefetch_related("entity_state_revisions")[:limit]
    )

    selected_ids = _valid_uuid_list(entity_ids)
    entities_qs = WorldEntity.objects.filter(project=project)
    if selected_ids is not None:
        entities_qs = entities_qs.filter(id__in=selected_ids)
    entities = list(
        entities_qs.order_by("-updated_at", "canonical_name", "created_at")[
            :MAX_ENTITY_SNAPSHOTS
        ]
    )

    return {
        "project_id": str(project.id),
        "shot_id": str(shot.id) if shot is not None else None,
        "last_n_shots": limit,
        "entities": [_entity_snapshot(entity) for entity in entities],
        "recent_shots": [
            {
                "id": str(recent.id),
                "title": recent.title or "",
                "order": recent.order,
                "summary": recent.summary or "",
                "entity_state_digest": _shot_entity_state_digest(recent),
            }
            for recent in recent_shots
        ],
    }


def _merge_section(base_value, state_value):
    if isinstance(base_value, dict) and isinstance(state_value, dict):
        return _deep_merge(base_value, state_value)
    if isinstance(state_value, dict):
        return copy.deepcopy(state_value)
    if isinstance(base_value, dict):
        return copy.deepcopy(base_value)
    return {}


def _json_scalar(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def project_entity_to_node_components(entity):
    """Project canonical entity state/components into ``SceneNode.components``.

    The projection is read-only and preserves stable identity ids and lock
    metadata.  Animation and physics are normalized through ``entity_system``
    so planner output cannot introduce malformed runtime structures.
    """
    base = copy.deepcopy(_as_dict(entity.components))
    state = copy.deepcopy(_as_dict(entity.state))

    base_identity = _as_dict(base.get("identity"))
    identity = copy.deepcopy(base_identity)
    state_identity = copy.deepcopy(_as_dict(state.get("identity")))
    identity.update(state_identity)
    if base_identity.get("stable_id") is not None:
        identity["stable_id"] = base_identity["stable_id"]
    identity.setdefault("label", entity.canonical_name)
    identity.setdefault("name", entity.canonical_name)
    identity["locked_fields"] = sorted(_identity_lock_keys(entity, state))
    identity["world_entity_id"] = str(entity.id)
    identity["kind"] = entity.kind
    base["identity"] = identity

    transform = copy.deepcopy(_as_dict(base.get("transform")))
    state_transform = _as_dict(state.get("transform"))
    for key, default in DEFAULT_TRANSFORM.items():
        if key in state_transform:
            transform[key] = copy.deepcopy(state_transform[key])
        elif key not in transform:
            transform[key] = copy.deepcopy(default)
    base["transform"] = transform

    animation = normalize_animation(
        _merge_section(base.get("animation"), state.get("animation"))
    )
    state_pose = _as_dict(_as_dict(state.get("skeleton")).get("pose"))
    if state_pose and not animation.get("pose"):
        animation["pose"] = copy.deepcopy(state_pose)
    base["animation"] = animation

    base["physics"] = normalize_physics(
        _merge_section(base.get("physics"), state.get("physics"))
    )

    mesh = copy.deepcopy(_as_dict(base.get("mesh")))
    model = _merge_section(base.get("model"), state.get("model"))
    if model.get("primary_asset_id") is not None:
        mesh["asset_id"] = _json_scalar(model.get("primary_asset_id"))
    if model.get("representation") is not None:
        mesh["representation"] = model.get("representation")
    base["mesh"] = mesh

    render = _merge_section(base.get("render"), state.get("render"))
    if render:
        base["render"] = render

    for key in ("appearance", "model", "props", "audio", "continuity", "skeleton"):
        if key in state:
            base[key] = _merge_section(base.get(key), state[key])

    base["world_entity_id"] = str(entity.id)
    return base
