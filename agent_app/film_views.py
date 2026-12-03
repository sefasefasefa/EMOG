"""Authenticated JSON API for film projects, world entities and shots.

The write path for canonical entity state is deliberately narrow: callers send
a structured JSON object and the state is applied through
``film_world.apply_world_entity_patch`` so identity locks and revision history
are preserved.  Free-form model prose is never written to world state here.
"""

import json
import math
from uuid import UUID

from django.db.models import Max
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_http_methods

from .film_world import apply_world_entity_patch, ensure_world_entity
from .models import (
    FilmProject,
    FilmSequence,
    FilmShot,
    Scene,
    WorldEntity,
    WorldEntityStateRevision,
)
from .permissions import current_user


def _json_error(message, status=400, **extra):
    payload = {"ok": False, "error": str(message)}
    payload.update(extra)
    return JsonResponse(payload, status=status)


def _parse_json_body(request):
    """Parse a JSON object body.  Raises ValueError for malformed input."""
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ValueError("request body must be valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("request body must be a JSON object")
    return data


def _read_json(request):
    try:
        return _parse_json_body(request), None
    except ValueError as exc:
        return None, _json_error(str(exc), status=400, code="invalid_json")


def _require_user(request):
    user = current_user(request)
    if not user:
        return None, _json_error("Authentication required", status=401)
    return user, None


def _uuid_or_404(value, message):
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        raise Http404(message)


def _project_for_user(project_id, user):
    return get_object_or_404(
        FilmProject,
        id=_uuid_or_404(project_id, "Invalid project id"),
        user=user,
    )


def _entity_for_user(entity_id, user):
    return get_object_or_404(
        WorldEntity.objects.select_related("project"),
        id=_uuid_or_404(entity_id, "Invalid entity id"),
        project__user=user,
    )


def _sequence_for_user(sequence_id, user):
    return get_object_or_404(
        FilmSequence.objects.select_related("project"),
        id=_uuid_or_404(sequence_id, "Invalid sequence id"),
        project__user=user,
    )


def _shot_for_user(shot_id, user):
    return get_object_or_404(
        FilmShot.objects.select_related("project", "sequence"),
        id=_uuid_or_404(shot_id, "Invalid shot id"),
        project__user=user,
    )


def _scene_for_user(scene_id, user):
    return get_object_or_404(
        Scene,
        id=_uuid_or_404(scene_id, "Invalid scene id"),
        user=user,
    )


def _iso(value):
    return value.isoformat() if value else None


def _serialize_project(project):
    return {
        "id": str(project.id),
        "title": project.title,
        "description": project.description or "",
        "status": project.status,
        "settings": project.settings or {},
        "active_sequence_id": (
            str(project.active_sequence_id)
            if project.active_sequence_id
            else None
        ),
        "created_at": _iso(project.created_at),
        "updated_at": _iso(project.updated_at),
    }


def _serialize_entity(entity):
    return {
        "id": str(entity.id),
        "project_id": str(entity.project_id),
        "entity_class_id": (
            str(entity.entity_class_id) if entity.entity_class_id else None
        ),
        "canonical_name": entity.canonical_name,
        "slug": entity.slug or "",
        "kind": entity.kind,
        "components": entity.components or {},
        "state": entity.state or {},
        "identity_lock": entity.identity_lock or [],
        "created_from": entity.created_from or {},
        "created_at": _iso(entity.created_at),
        "updated_at": _iso(entity.updated_at),
    }


def _serialize_sequence(sequence):
    return {
        "id": str(sequence.id),
        "project_id": str(sequence.project_id),
        "name": sequence.name,
        "order": sequence.order,
        "synopsis": sequence.synopsis or "",
        "created_at": _iso(sequence.created_at),
        "updated_at": _iso(sequence.updated_at),
    }


def _serialize_shot(shot):
    return {
        "id": str(shot.id),
        "project_id": str(shot.project_id),
        "sequence_id": str(shot.sequence_id),
        "scene_id": str(shot.scene_id) if shot.scene_id else None,
        "order": shot.order,
        "title": shot.title or "",
        "summary": shot.summary or "",
        "prompt": shot.prompt or "",
        "status": shot.status,
        "duration_sec": shot.duration_sec,
        "continuity_snapshot": shot.continuity_snapshot or {},
        "render_job_id": str(shot.render_job_id) if shot.render_job_id else None,
        "created_at": _iso(shot.created_at),
        "updated_at": _iso(shot.updated_at),
    }


def _serialize_revision(revision):
    return {
        "id": str(revision.id),
        "world_entity_id": str(revision.world_entity_id),
        "scene_id": str(revision.scene_id) if revision.scene_id else None,
        "shot_id": str(revision.shot_id) if revision.shot_id else None,
        "source": revision.source,
        "patch": revision.patch or {},
        "snapshot": revision.snapshot or {},
        "actor_user_id": (
            str(revision.actor_user_id) if revision.actor_user_id else None
        ),
        "created_at": _iso(revision.created_at),
    }


def _clean_text(value, *, field, max_length=None, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{field} is required")
    if max_length is not None:
        value = value[:max_length]
    return value


def _as_dict(value, *, field):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a JSON object")
    return value


def _as_entity_object(value, *, field):
    parsed = _as_dict(value, field=field)
    if "identity" in parsed and not isinstance(parsed["identity"], dict):
        raise ValueError(f"{field}.identity must be a JSON object")
    return parsed


def _as_int(value, *, field, required=False):
    if value is None or value == "":
        if required:
            raise ValueError(f"{field} is required")
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field} must be an integer")
    return parsed


def _as_number(value, *, field, minimum=None):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{field} must be a finite number")
    if minimum is not None and parsed < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return parsed


def _valid_status(value, *, choices, field, default):
    status = _clean_text(value, field=field, max_length=24)
    if not status:
        return default
    allowed = {choice[0] for choice in choices}
    if status not in allowed:
        raise ValueError(f"unsupported {field}: {status!r}")
    return status


@require_http_methods(["GET", "POST"])
def film_projects_api(request):
    user, err = _require_user(request)
    if err:
        return err

    if request.method == "GET":
        projects = FilmProject.objects.filter(user=user).order_by(
            "-updated_at", "-created_at"
        )
        return JsonResponse(
            {"ok": True, "projects": [_serialize_project(p) for p in projects]}
        )

    data, err = _read_json(request)
    if err:
        return err
    try:
        title = _clean_text(
            data.get("title"), field="title", max_length=200, required=True
        )
        description = _clean_text(
            data.get("description"), field="description"
        )
        status = _valid_status(
            data.get("status"),
            choices=(("draft", "Draft"), ("active", "Active"), ("archived", "Archived")),
            field="status",
            default="draft",
        )
        project_settings = _as_dict(
            data.get("settings"), field="settings"
        )
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_project")

    project = FilmProject.objects.create(
        user=user,
        title=title,
        description=description,
        status=status,
        settings=project_settings,
    )
    return JsonResponse(
        {"ok": True, "project": _serialize_project(project)}, status=201
    )


@require_http_methods(["GET", "PATCH"])
def film_project_detail_api(request, project_id):
    user, err = _require_user(request)
    if err:
        return err
    project = _project_for_user(project_id, user)

    if request.method == "GET":
        return JsonResponse(
            {"ok": True, "project": _serialize_project(project)}
        )

    data, err = _read_json(request)
    if err:
        return err
    try:
        if "title" in data:
            project.title = _clean_text(
                data.get("title"),
                field="title",
                max_length=200,
                required=True,
            )
        if "description" in data:
            project.description = _clean_text(
                data.get("description"), field="description"
            )
        if "status" in data:
            project.status = _valid_status(
                data.get("status"),
                choices=(
                    ("draft", "Draft"),
                    ("active", "Active"),
                    ("archived", "Archived"),
                ),
                field="status",
                default=project.status,
            )
        if "settings" in data:
            incoming = _as_dict(data.get("settings"), field="settings")
            project.settings = {**(project.settings or {}), **incoming}
        if "active_sequence_id" in data:
            active_id = data.get("active_sequence_id")
            if active_id in (None, ""):
                project.active_sequence = None
            else:
                project.active_sequence = get_object_or_404(
                    FilmSequence,
                    id=_uuid_or_404(active_id, "Invalid sequence id"),
                    project=project,
                )
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_project")

    project.save()
    return JsonResponse(
        {"ok": True, "project": _serialize_project(project)}
    )


@require_http_methods(["GET", "POST"])
def film_entities_api(request, project_id):
    user, err = _require_user(request)
    if err:
        return err
    project = _project_for_user(project_id, user)

    if request.method == "GET":
        entities = project.world_entities.all()
        kind = (request.GET.get("kind") or "").strip()
        if kind:
            entities = entities.filter(kind=kind)
        return JsonResponse(
            {
                "ok": True,
                "entities": [_serialize_entity(e) for e in entities],
            }
        )

    data, err = _read_json(request)
    if err:
        return err
    try:
        name = _clean_text(
            data.get("canonical_name", data.get("name")),
            field="canonical_name",
            max_length=200,
            required=True,
        )
        kind_value = data.get("kind", "other")
        if kind_value is None or kind_value == "":
            kind_value = "other"
        kind = _clean_text(
            kind_value, field="kind", max_length=24
        ).lower()
        validated_kind = _valid_status(
            kind,
            choices=WorldEntity.KIND_CHOICES,
            field="kind",
            default="other",
        )
        defaults = {}
        if "state" in data:
            defaults["state"] = _as_entity_object(
                data.get("state"), field="state"
            )
        if "components" in data:
            defaults["components"] = _as_entity_object(
                data.get("components"), field="components"
            )
        if "identity_lock" in data:
            identity_lock = data.get("identity_lock")
            if not isinstance(identity_lock, (list, tuple, str)):
                raise ValueError("identity_lock must be a string or list")
            defaults["identity_lock"] = identity_lock
        source_value = data.get("source", "manual")
        if source_value is None or source_value == "":
            source_value = "manual"
        source = _clean_text(
            source_value,
            field="source",
            max_length=24,
        )
        entity, created = ensure_world_entity(
            project,
            name=name,
            kind=validated_kind,
            defaults=defaults,
            source=source,
        )
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_entity")

    return JsonResponse(
        {
            "ok": True,
            "entity": _serialize_entity(entity),
            "created": created,
        },
        status=201 if created else 200,
    )


@require_http_methods(["GET", "PATCH"])
def film_entity_detail_api(request, entity_id):
    user, err = _require_user(request)
    if err:
        return err
    entity = _entity_for_user(entity_id, user)

    if request.method == "GET":
        return JsonResponse(
            {"ok": True, "entity": _serialize_entity(entity)}
        )

    data, err = _read_json(request)
    if err:
        return err

    if "state_patch" in data:
        patch = data.get("state_patch")
    elif "patch" in data:
        patch = data.get("patch")
    else:
        return _json_error(
            "state_patch must be a JSON object",
            status=400,
            code="invalid_patch",
        )

    if not isinstance(patch, dict):
        return _json_error(
            "state_patch must be a JSON object",
            status=400,
            code="invalid_patch",
        )

    source_value = data.get("source", "edit")
    if source_value is None or source_value == "":
        source_value = "edit"
    try:
        source = _clean_text(
            source_value, field="source", max_length=24
        )
    except ValueError as exc:
        return _json_error(
            str(exc), status=400, code="invalid_source"
        )
    allowed_sources = {choice[0] for choice in WorldEntityStateRevision.SOURCE_CHOICES}
    if source not in allowed_sources:
        return _json_error(
            f"unsupported source: {source!r}",
            status=400,
            code="invalid_source",
        )

    shot = None
    if data.get("shot_id") not in (None, ""):
        shot = _shot_for_user(data.get("shot_id"), user)

    try:
        revision = apply_world_entity_patch(
            entity,
            patch,
            source=source,
            shot=shot,
            actor_user=user,
        )
    except ValueError as exc:
        return _json_error(
            str(exc), status=400, code="invalid_patch"
        )

    return JsonResponse(
        {
            "ok": True,
            "entity": _serialize_entity(entity),
            "revision": _serialize_revision(revision),
        }
    )


@require_http_methods(["GET"])
def film_entity_revisions_api(request, entity_id):
    user, err = _require_user(request)
    if err:
        return err
    entity = _entity_for_user(entity_id, user)

    try:
        limit = _as_int(request.GET.get("limit"), field="limit") or 100
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_limit")
    limit = max(1, min(limit, 200))

    revisions = entity.revisions.all().order_by("-created_at", "-id")[:limit]
    return JsonResponse(
        {
            "ok": True,
            "revisions": [_serialize_revision(r) for r in revisions],
        }
    )


@require_http_methods(["GET", "POST"])
def film_sequences_api(request, project_id):
    user, err = _require_user(request)
    if err:
        return err
    project = _project_for_user(project_id, user)

    if request.method == "GET":
        sequences = project.sequences.all()
        return JsonResponse(
            {
                "ok": True,
                "sequences": [_serialize_sequence(s) for s in sequences],
            }
        )

    data, err = _read_json(request)
    if err:
        return err
    try:
        name = _clean_text(
            data.get("name"), field="name", max_length=200, required=True
        )
        synopsis = _clean_text(data.get("synopsis"), field="synopsis")
        order = _as_int(data.get("order"), field="order")
        if order is None:
            current_max = project.sequences.aggregate(max_order=Max("order"))[
                "max_order"
            ]
            order = (current_max or 0) + 1
    except ValueError as exc:
        return _json_error(
            str(exc), status=400, code="invalid_sequence"
        )

    sequence = FilmSequence.objects.create(
        project=project,
        name=name,
        order=order,
        synopsis=synopsis,
    )
    return JsonResponse(
        {"ok": True, "sequence": _serialize_sequence(sequence)}, status=201
    )


@require_http_methods(["GET", "POST"])
def film_shots_api(request, sequence_id):
    user, err = _require_user(request)
    if err:
        return err
    sequence = _sequence_for_user(sequence_id, user)

    if request.method == "GET":
        shots = sequence.shots.all()
        return JsonResponse(
            {"ok": True, "shots": [_serialize_shot(s) for s in shots]}
        )

    data, err = _read_json(request)
    if err:
        return err
    try:
        title = _clean_text(
            data.get("title"), field="title", max_length=200
        )
        summary = _clean_text(data.get("summary"), field="summary")
        prompt = _clean_text(data.get("prompt"), field="prompt")
        status = _valid_status(
            data.get("status"),
            choices=FilmShot.STATUS_CHOICES,
            field="status",
            default="draft",
        )
        duration_sec = _as_number(
            data.get("duration_sec"), field="duration_sec", minimum=0
        )
        if duration_sec is None:
            duration_sec = 0.0
        order = _as_int(data.get("order"), field="order")
        if order is None:
            current_max = sequence.shots.aggregate(max_order=Max("order"))[
                "max_order"
            ]
            order = (current_max or 0) + 1
        continuity_snapshot = _as_dict(
            data.get("continuity_snapshot"), field="continuity_snapshot"
        )
        scene = None
        if data.get("scene_id") not in (None, ""):
            scene = _scene_for_user(data.get("scene_id"), user)
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_shot")

    shot = FilmShot.objects.create(
        project=sequence.project,
        sequence=sequence,
        scene=scene,
        order=order,
        title=title,
        summary=summary,
        prompt=prompt,
        status=status,
        duration_sec=duration_sec,
        continuity_snapshot=continuity_snapshot,
    )
    return JsonResponse(
        {"ok": True, "shot": _serialize_shot(shot)}, status=201
    )
