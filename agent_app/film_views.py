"""Authenticated JSON API for film projects, world entities and shots.

The write path for canonical entity state is deliberately narrow: callers send
a structured JSON object and the state is applied through
``film_world.apply_world_entity_patch`` so identity locks and revision history
are preserved.  Free-form model prose is never written to world state here.
"""

import json
import logging
import math
import os
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_http_methods

from . import scene_generation
from .film_planner import apply_plan, build_plan_or_fallback, validate_plan
from .film_world import (
    apply_world_entity_patch,
    build_continuity_snapshot,
    ensure_world_entity,
)
from .media_validation import (
    InvalidMediaError,
    SCENE_ASSET_ALLOWED_EXTENSIONS,
    scene_asset_file_type_for_extension,
    validate_uploaded_media,
    world_asset_kind_for_extension,
)
from .models import (
    FilmProject,
    FilmSequence,
    FilmShot,
    Scene,
    SceneAsset,
    WorldAsset,
    WorldEntity,
    WorldEntityStateRevision,
)
from .permissions import current_user

logger = logging.getLogger(__name__)

# Internal scene that stores the uploaded film assets.  It is owned by the
# uploading user and reused for every upload of that user.
FILM_LIBRARY_SCENE_PURPOSE = "film_asset_library"
FILM_LIBRARY_SCENE_NAME = "Film Asset Library"

# Structured analysis metadata limits.
ANALYSIS_TEXT_LIMIT = 2000
ANALYSIS_TAG_LIMIT = 120
PROMPT_TEXT_LIMIT = 2000
FILM_MESSAGE_TEXT_LIMIT = 2000
FILM_ATTACHMENT_LIMIT = 20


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


def _read_json(request, *, error_code="invalid_json"):
    """Parse a JSON object body, answering with ``error_code`` on failure."""
    try:
        return _parse_json_body(request), None
    except ValueError as exc:
        return None, _json_error(str(exc), status=400, code=error_code)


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


def _validate_describe_edit_payload(data, project):
    """Validate a describe/edit request without mutating the world.

    Returns the normalized message and the canonical ids of the validated
    attachments, in request order.  Only same-project ``WorldAsset`` ids are
    accepted; URLs, file paths and unvalidated objects are rejected.
    """
    raw_message = data.get("message")
    if not isinstance(raw_message, str):
        raise ValueError("message must be a string")
    if len(raw_message) > FILM_MESSAGE_TEXT_LIMIT:
        raise ValueError(
            f"message must be at most {FILM_MESSAGE_TEXT_LIMIT} characters"
        )
    message = raw_message.strip()
    if not message:
        raise ValueError("message must not be empty")

    attachments = data.get("attachments", [])
    if not isinstance(attachments, list):
        raise ValueError("attachments must be a list")
    if len(attachments) > FILM_ATTACHMENT_LIMIT:
        raise ValueError(
            f"attachments must contain at most {FILM_ATTACHMENT_LIMIT} items"
        )

    attachment_asset_ids = []
    for attachment in attachments:
        if isinstance(attachment, str):
            asset_reference = attachment
        elif isinstance(attachment, dict) and set(attachment) == {"asset_id"}:
            asset_reference = attachment.get("asset_id")
            if not isinstance(asset_reference, str):
                raise ValueError("attachment asset_id must be a string")
        else:
            raise ValueError(
                "attachments must contain WorldAsset ids or {asset_id: ...} objects"
            )
        try:
            asset_id = UUID(asset_reference)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(
                "attachments must contain valid WorldAsset UUID references"
            ) from exc
        # A valid but unavailable/foreign asset is intentionally hidden as 404.
        get_object_or_404(
            WorldAsset,
            id=asset_id,
            project=project,
        )
        attachment_asset_ids.append(str(asset_id))
    return message, attachment_asset_ids


def _world_asset_for_user(asset_id, user):
    return get_object_or_404(
        WorldAsset.objects.select_related("project", "world_entity", "scene_asset"),
        id=_uuid_or_404(asset_id, "Invalid asset id"),
        project__user=user,
    )


def _remove_stored_upload(scene_asset):
    """Delete a file that was written to storage before a failed upload.

    The database rows are rolled back by the surrounding transaction, but a
    storage write is not transactional.  Only a file that was actually
    written (``_committed``) is removed, so an unrelated file with the same
    name can never be deleted.
    """
    if scene_asset is None:
        return
    field_file = getattr(scene_asset, "file", None)
    if field_file is None:
        return
    try:
        if not getattr(field_file, "_committed", False):
            return
        name = getattr(field_file, "name", "") or ""
        if not name:
            return
        field_file.storage.delete(name)
        field_file.name = None
    except Exception:
        logger.warning("Could not remove stored upload file", exc_info=True)


def _film_library_scene(user):
    """Return (or create) the user's internal film asset library scene."""
    scene = (
        Scene.objects.filter(
            user=user, meta__purpose=FILM_LIBRARY_SCENE_PURPOSE
        )
        .order_by("created_at", "id")
        .first()
    )
    if scene is None:
        scene = Scene.objects.create(
            user=user,
            name=FILM_LIBRARY_SCENE_NAME,
            description=(
                "Film projelerine yuklenen asset'ler icin ic library sahnesi."
            ),
            settings={},
            meta={"purpose": FILM_LIBRARY_SCENE_PURPOSE, "internal": True},
        )
    return scene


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


def _serialize_scene_asset(asset, request=None):
    url = ""
    try:
        if asset.file:
            url = asset.file.url
            if request is not None:
                url = request.build_absolute_uri(url)
    except Exception:
        url = ""
    return {
        "id": str(asset.id),
        "scene_id": str(asset.scene_id) if asset.scene_id else None,
        "name": asset.name or "",
        "file_type": asset.file_type,
        "url": url,
        "metadata": asset.metadata or {},
        "created_at": _iso(asset.created_at),
        "updated_at": _iso(asset.updated_at),
    }


def _serialize_world_asset(asset):
    return {
        "id": str(asset.id),
        "project_id": str(asset.project_id),
        "world_entity_id": (
            str(asset.world_entity_id) if asset.world_entity_id else None
        ),
        "scene_asset_id": (
            str(asset.scene_asset_id) if asset.scene_asset_id else None
        ),
        "name": asset.name or "",
        "kind": asset.kind,
        "source": asset.source,
        "status": asset.status,
        "analysis": asset.analysis or {},
        "derived_from": asset.derived_from or [],
        "transform_job_id": (
            str(asset.transform_job_id) if asset.transform_job_id else None
        ),
        "created_at": _iso(asset.created_at),
        "updated_at": _iso(asset.updated_at),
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


def _describe_edit_shot_api(request, shot_id, source):
    """Plan and atomically apply one describe/edit request to an owned shot."""
    user, err = _require_user(request)
    if err:
        return err
    shot = _shot_for_user(shot_id, user)

    data, err = _read_json(request, error_code="invalid_request")
    if err:
        return err
    try:
        message, attachment_asset_ids = _validate_describe_edit_payload(
            data, shot.project
        )
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_request")

    snapshot = build_continuity_snapshot(
        shot.project,
        shot=shot,
        last_n_shots=5,
    )
    try:
        plan = build_plan_or_fallback(
            message=message,
            snapshot=snapshot,
            shot=shot,
            user=user,
            attachment_asset_ids=attachment_asset_ids,
            source=source,
        )
    except Exception as exc:
        logger.warning("Film planner failed: %s", exc)
        return _json_error("Planner output is invalid", status=400, code="invalid_plan")

    try:
        plan = validate_plan(plan)
    except (TypeError, ValueError) as exc:
        logger.info("Film plan validation failed: %s", exc)
        return _json_error("Planner output is invalid", status=400, code="invalid_plan")

    try:
        # The outer transaction keeps the applied world state, shot metadata
        # and the encoded response in one atomic unit.  The response is built
        # inside the block because ``JsonResponse`` encodes eagerly: an
        # encoding failure must roll the world changes back instead of
        # committing them behind a 500.
        with transaction.atomic():
            result = apply_plan(
                plan,
                project=shot.project,
                shot=shot,
                user=user,
                source=source,
                message=message,
            )
            shot.refresh_from_db()
            payload = {"ok": True, "shot": _serialize_shot(shot), **result}
            response = JsonResponse(payload)
    except ValueError as exc:
        logger.info("Film plan could not be applied: %s", exc)
        return _json_error("Planner output is invalid", status=400, code="invalid_plan")

    return response


@require_http_methods(["POST"])
def film_shot_describe_api(request, shot_id):
    return _describe_edit_shot_api(request, shot_id, source="prompt")


@require_http_methods(["POST"])
def film_shot_edit_api(request, shot_id):
    return _describe_edit_shot_api(request, shot_id, source="edit")


@require_http_methods(["POST"])
def film_shot_suggestion_apply_api(request, shot_id):
    """Apply one approved entity suggestion to an owned shot."""
    user, err = _require_user(request)
    if err:
        return err
    shot = _shot_for_user(shot_id, user)

    data, err = _read_json(request, error_code="invalid_request")
    if err:
        return err
    if not isinstance(data, dict):
        return _json_error("suggestion must be a JSON object", status=400, code="invalid_request")
    name = data.get("name")
    kind = data.get("kind", "character")
    if not isinstance(name, str) or not name.strip():
        return _json_error("suggestion name must be a non-empty string", status=400, code="invalid_request")
    if not isinstance(kind, str):
        return _json_error("suggestion kind must be a string", status=400, code="invalid_request")
    name = name.strip()[:200]
    if kind not in {choice[0] for choice in WorldEntity.KIND_CHOICES}:
        return _json_error("unsupported suggestion kind", status=400, code="invalid_request")

    plan = {
        "entities": [{"name": name, "kind": kind, "state_patch": {}}],
        "scene_updates": {},
        "timeline_actions": [],
        "notes": [],
    }
    with transaction.atomic():
        try:
            result = apply_plan(
                plan,
                project=shot.project,
                shot=shot,
                user=user,
                source="edit",
                message=None,
            )
        except ValueError as exc:
            logger.info("Film suggestion could not be applied: %s", exc)
            return _json_error(
                "Suggestion could not be applied", status=400, code="invalid_plan"
            )
        shot.refresh_from_db()
        payload = {"ok": True, "shot": _serialize_shot(shot), **result}
        response = JsonResponse(payload)
    return response


def _parse_bool_flag(value, field, default=True):
    """Strictly parse a boolean execution flag.

    Returns ``(value, error)``.  An unrecognised value is an error instead
    of silently falling back to the default, so a malformed request can
    never start a job with an unexpected execution mode.
    """
    if value is None:
        return default, None
    if isinstance(value, bool):
        return value, None
    if isinstance(value, int) and value in (0, 1):
        return bool(value), None
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True, None
        if lowered in ("0", "false", "no", "off"):
            return False, None
    return None, f"{field} must be a boolean"


def _validate_analysis_payload(payload):
    """Validate structured analysis metadata.

    Raises ``ValueError`` for malformed payloads so the caller can answer with
    a controlled 400 before anything is written.
    """
    if not isinstance(payload, dict):
        raise ValueError("analysis must be a JSON object")

    clean = {}
    for key, value in payload.items():
        if not isinstance(key, str):
            raise ValueError("analysis keys must be strings")
        clean[key] = value

    description = clean.get("description")
    if description is not None:
        if not isinstance(description, str):
            raise ValueError("analysis.description must be a string")
        clean["description"] = description[:ANALYSIS_TEXT_LIMIT]

    tags = clean.get("tags")
    if tags is not None:
        if not isinstance(tags, (list, tuple)):
            raise ValueError("analysis.tags must be a list of strings")
        for tag in tags:
            if not isinstance(tag, str):
                raise ValueError("analysis.tags must be a list of strings")
        clean["tags"] = [tag[:ANALYSIS_TAG_LIMIT] for tag in tags]

    confidence = clean.get("confidence")
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ValueError("analysis.confidence must be a number between 0 and 1")
        try:
            confidence_value = float(confidence)
        except (OverflowError, ValueError, TypeError):
            # A huge JSON integer cannot be represented as a float.
            raise ValueError(
                "analysis.confidence must be a number between 0 and 1"
            ) from None
        if not math.isfinite(confidence_value) or not (
            0.0 <= confidence_value <= 1.0
        ):
            raise ValueError("analysis.confidence must be between 0 and 1")
        clean["confidence"] = confidence_value

    detected_kind = clean.get("detected_kind")
    if detected_kind is not None:
        allowed = {choice[0] for choice in WorldAsset.KIND_CHOICES}
        if not isinstance(detected_kind, str) or detected_kind not in allowed:
            raise ValueError("analysis.detected_kind must be a supported asset kind")

    dimensions = clean.get("dimensions")
    if dimensions is not None:
        if not isinstance(dimensions, dict):
            raise ValueError("analysis.dimensions must be a JSON object")
        for axis in ("width", "height"):
            value = dimensions.get(axis)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(
                    "analysis.dimensions values must be positive integers"
                )

    suggestions = clean.get("suggestions")
    if suggestions is not None and not isinstance(suggestions, dict):
        raise ValueError("analysis.suggestions must be a JSON object")

    return clean


@require_http_methods(["GET", "POST"])
def film_project_assets_api(request, project_id):
    """List a project library or ingest an uploaded 2D/3D asset.

    ``GET`` returns the project's ``WorldAsset`` rows (newest first) so the
    Studio Film console can rebuild its asset library from the server after a
    reload.  ``POST`` ingests a new upload.  Both verbs are ownership scoped
    through ``_project_for_user``: a foreign or unknown project id is a 404
    and never leaks another user's assets.
    """
    user, err = _require_user(request)
    if err:
        return err
    project = _project_for_user(project_id, user)

    if request.method == "GET":
        assets = (
            WorldAsset.objects.filter(project=project)
            .order_by("-created_at", "-id")
        )
        return JsonResponse(
            {
                "ok": True,
                "assets": [_serialize_world_asset(asset) for asset in assets],
            }
        )

    upload = request.FILES.get("file") or request.FILES.get("asset")
    if not upload:
        return _json_error(
            "Dosya gerekli (file)", status=400, code="missing_file"
        )

    raw_name = request.POST.get("name")
    if raw_name in (None, ""):
        name = os.path.basename(upload.name or "") or "asset"
    elif not isinstance(raw_name, str):
        return _json_error(
            "name must be a string", status=400, code="invalid_asset"
        )
    else:
        name = raw_name.strip() or (os.path.basename(upload.name or "") or "asset")
    name = name[:255]

    ext = os.path.splitext(upload.name or "")[1].lower()
    if ext == ".bin":
        return _json_error(
            "Ayrı .bin buffer yükleme desteklenmiyor; GLB veya gömülü buffer "
            "içeren glTF kullanın.",
            status=400,
            code="unsupported_file_type",
        )
    if ext not in SCENE_ASSET_ALLOWED_EXTENSIONS:
        return _json_error(
            f"Desteklenmeyen dosya türü: {ext}",
            status=400,
            code="unsupported_file_type",
        )

    max_bytes = int(getattr(settings, "SCENE_ASSET_MAX_BYTES", 50 * 1024 * 1024))
    if upload.size and upload.size > max_bytes:
        return _json_error(
            f"Dosya çok büyük (max {max_bytes} bayt)",
            status=413,
            code="file_too_large",
        )

    try:
        validate_uploaded_media(
            upload,
            allowed_exts=SCENE_ASSET_ALLOWED_EXTENSIONS,
            kind="scene",
        )
    except InvalidMediaError as exc:
        return _json_error(str(exc), status=400, code="invalid_file_content")

    detected_kind = world_asset_kind_for_extension(ext)
    requested_kind = request.POST.get("kind")
    if requested_kind not in (None, ""):
        if (
            not isinstance(requested_kind, str)
            or requested_kind.strip().lower() != detected_kind
        ):
            return _json_error(
                f"Unsupported asset kind for '{ext}': {requested_kind!r}",
                status=400,
                code="invalid_asset_kind",
            )

    entity = None
    entity_id = request.POST.get("entity_id")
    if entity_id not in (None, ""):
        entity = get_object_or_404(
            WorldEntity,
            id=_uuid_or_404(entity_id, "Invalid entity id"),
            project=project,
        )

    scene_asset = None
    try:
        # The database rows are written atomically; the stored file is
        # compensated separately because a storage write is not part of the
        # database transaction.
        with transaction.atomic():
            library = _film_library_scene(user)
            scene_asset = SceneAsset(
                user=user,
                scene=library,
                name=name,
                file=upload,
                file_type=scene_asset_file_type_for_extension(ext),
                metadata={
                    "original_name": upload.name or "",
                    "size": int(upload.size or 0),
                    "content_type": getattr(upload, "content_type", "") or "",
                    "source": "film_upload",
                },
            )
            scene_asset.save(force_insert=True)
            world_asset = WorldAsset.objects.create(
                project=project,
                world_entity=entity,
                scene_asset=scene_asset,
                name=name,
                kind=detected_kind,
                source="upload",
                status="pending",
                analysis={},
                derived_from=[],
            )
    except Exception:
        _remove_stored_upload(scene_asset)
        logger.exception("Film asset upload failed")
        return _json_error(
            "Asset could not be stored", status=500, code="asset_storage_error"
        )
    return JsonResponse(
        {
            "ok": True,
            "asset": _serialize_world_asset(world_asset),
            "scene_asset": _serialize_scene_asset(scene_asset, request),
        },
        status=201,
    )


@require_http_methods(["POST"])
def film_asset_analyze_api(request, asset_id):
    """Store structured analysis metadata for an ingested asset."""
    user, err = _require_user(request)
    if err:
        return err
    asset = _world_asset_for_user(asset_id, user)

    data, err = _read_json(request)
    if err:
        return err

    payload = data.get("analysis") if "analysis" in data else data
    try:
        clean = _validate_analysis_payload(payload)
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_analysis")

    analysis = {
        "detected_kind": asset.kind,
        "source": "local",
    }
    scene_asset = asset.scene_asset
    if scene_asset is not None:
        analysis["file_type"] = scene_asset.file_type
        metadata = scene_asset.metadata or {}
        if metadata.get("original_name"):
            analysis["original_name"] = metadata["original_name"]
        if metadata.get("size") is not None:
            analysis["size"] = metadata["size"]
    # A later analysis replaces the analysis payload but must not drop the
    # recorded conversion outcome/lineage.
    previous_analysis = asset.analysis or {}
    previous_conversion = previous_analysis.get("conversion")
    if isinstance(previous_conversion, dict):
        analysis["conversion"] = previous_conversion
    previous_conversions = previous_analysis.get("conversions")
    if isinstance(previous_conversions, list):
        analysis["conversions"] = previous_conversions
    analysis.update(clean)

    asset.analysis = analysis
    if asset.status != "converting":
        asset.status = "ready"
    asset.save(update_fields=["analysis", "status", "updated_at"])

    return JsonResponse(
        {"ok": True, "asset": _serialize_world_asset(asset)}, status=200
    )


@require_http_methods(["POST"])
def film_asset_convert_api(request, asset_id):
    """Queue an async 2D->3D conversion job for an ingested asset."""
    user, err = _require_user(request)
    if err:
        return err
    asset = _world_asset_for_user(asset_id, user)

    data, err = _read_json(request)
    if err:
        return err

    target = data.get("target")
    if target in (None, ""):
        target = "3d_model"
    elif not isinstance(target, str):
        return _json_error(
            "target must be a string", status=400, code="invalid_target"
        )
    else:
        target = target.strip().lower()
    if target != "3d_model":
        return _json_error(
            f"Unsupported conversion target: {target!r}",
            status=400,
            code="invalid_target",
        )

    mode = data.get("mode")
    if mode in (None, ""):
        mode = "image_to_3d"
    elif not isinstance(mode, str):
        return _json_error(
            "mode must be a string", status=400, code="invalid_mode"
        )
    else:
        mode = mode.strip().lower()
    if mode != "image_to_3d":
        return _json_error(
            f"Unsupported conversion mode: {mode!r}",
            status=400,
            code="invalid_mode",
        )

    provider = data.get("provider")
    if provider in (None, ""):
        provider = ""
    elif not isinstance(provider, str):
        return _json_error(
            "provider must be a string", status=400, code="invalid_provider"
        )
    else:
        provider = provider.strip().lower()
        if provider == "procedural":
            return _json_error(
                "The procedural provider cannot convert 2D images to 3D; "
                "choose an image-to-3D provider.",
                status=400,
                code="invalid_provider",
            )
        if provider not in scene_generation.ASSET_CONVERSION_PROVIDERS:
            return _json_error(
                f"Invalid provider for image_to_3d conversion: {provider!r}",
                status=400,
                code="invalid_provider",
            )

    prompt = data.get("prompt")
    if prompt in (None, ""):
        prompt = ""
    elif not isinstance(prompt, str):
        return _json_error(
            "prompt must be a string", status=400, code="invalid_prompt"
        )
    else:
        prompt = prompt[:PROMPT_TEXT_LIMIT]

    run, run_error = _parse_bool_flag(data.get("run"), "run", default=True)
    if run_error:
        return _json_error(run_error, status=400, code="invalid_run_flag")
    background, background_error = _parse_bool_flag(
        data.get("background"), "background", default=True
    )
    if background_error:
        return _json_error(
            background_error, status=400, code="invalid_background_flag"
        )

    # A 2D->3D conversion needs a readable 2D source.
    if asset.kind != "2d_image":
        return _json_error(
            f"image_to_3d requires a 2D image source asset; got {asset.kind!r}",
            status=400,
            code="unsupported_source_kind",
        )
    scene_asset = asset.scene_asset
    if scene_asset is None or not scene_asset.file:
        return _json_error(
            "The asset has no readable source file to convert.",
            status=400,
            code="missing_asset_source",
        )

    # The provider input is always the server-side media URL of the uploaded
    # file on the *configured public origin*.  The request Host is never
    # trusted (ALLOWED_HOSTS is '*'), and client supplied URLs are ignored,
    # so the endpoint can never be used to reach a private network.
    try:
        input_path = scene_generation.build_public_media_url(scene_asset.file.url)
    except Exception:
        input_path = ""
    if not input_path:
        return _json_error(
            "No public media origin is configured for provider input URLs.",
            status=400,
            code="invalid_input_path",
        )
    if not scene_generation.is_safe_external_http_url(input_path):
        return _json_error(
            "The provider input URL must be a publicly reachable http(s) URL.",
            status=400,
            code="invalid_input_path",
        )

    library = _film_library_scene(user)
    entity = asset.world_entity

    try:
        job = scene_generation.create_asset_conversion_job(
            user=user,
            scene=library,
            world_asset=asset,
            entity=entity,
            provider=provider,
            mode=mode,
            target=target,
            prompt=prompt,
            input_path=input_path,
        )
    except ValueError as exc:
        return _json_error(str(exc), status=400, code="invalid_asset_source")

    if run and job.status == "pending":
        try:
            scene_generation.run_asset_conversion_job(
                str(job.id), background=background
            )
        except Exception as exc:
            logger.exception("Asset conversion job error: %s", exc)
        try:
            job.refresh_from_db()
        except Exception:
            pass
    try:
        asset.refresh_from_db()
    except Exception:
        pass

    return JsonResponse(
        {
            "ok": True,
            "job": scene_generation.serialize_job(job, request),
            "asset": _serialize_world_asset(asset),
        },
        status=202,
    )
