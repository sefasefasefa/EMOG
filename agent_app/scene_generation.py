"""Async 3D generation jobs and provider hooks.

- Procedural provider: uçtan uca çalışır (EntityClass instantiate / basit üretim).
- Harici text/image-to-3D provider'lar: API anahtarı/konfigürasyon varsa gerçek HTTP entegrasyonu,
  yoksa hook modunda açıklayıcı durum döner.
"""

from __future__ import annotations

import base64
import copy
import ipaddress
import json
import logging
import os
import random
import socket
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Providers that can actually turn an uploaded 2D image into a 3D model.
# The built-in ``procedural`` provider is intentionally excluded: it cannot
# convert images and must never be used as a fake image->3D fallback.
ASSET_CONVERSION_PROVIDERS = (
    "meshy",
    "tripo",
    "external_image_to_3d",
    "generic",
)

KNOWN_PROVIDERS = (
    "procedural",
    "meshy",
    "tripo",
    "external_text_to_3d",
    "external_image_to_3d",
    "generic",
)


def _cfg() -> dict:
    cfg = {}
    try:
        raw = getattr(settings, "SCENE_GENERATION", None)
        if isinstance(raw, dict):
            cfg = dict(raw)
    except Exception:
        cfg = {}
    return cfg


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or "").strip()


def _resolve_host_addresses(host: str, port: int):
    """Resolve ``host`` to its IP addresses.

    This is the DNS boundary of the URL safety guard.  It is a separate
    function so tests can stub name resolution instead of performing real
    network calls.
    """
    try:
        infos = socket.getaddrinfo(
            host, port, proto=socket.IPPROTO_TCP
        )
    except Exception:
        return []
    addresses = []
    for info in infos or []:
        sockaddr = info[4] if len(info) > 4 else None
        if not sockaddr:
            continue
        addresses.append(sockaddr[0])
    return addresses


def is_safe_external_http_url(url: str, *, allow_http: bool = True) -> bool:
    """SSRF guard: only public http(s) URLs with globally routable IPs."""
    try:
        raw = str(url or "").strip()
        p = urlparse(raw)
        if p.scheme not in (("http", "https") if allow_http else ("https",)):
            return False
        host = (p.hostname or "").strip().lower().rstrip(".")
        if not host or host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
            return False
        if p.username or p.password:
            return False
        try:
            ips = [ipaddress.ip_address(host)]
        except Exception:
            ips = []
            for address in _resolve_host_addresses(
                host, p.port or (443 if p.scheme == "https" else 80)
            ):
                try:
                    ips.append(ipaddress.ip_address(address))
                except Exception:
                    return False
        if not ips:
            return False
        return all(
            ip.is_global
            and not ip.is_private
            and not ip.is_loopback
            and not ip.is_link_local
            and not ip.is_multicast
            and not ip.is_reserved
            and not ip.is_unspecified
            for ip in ips
        )
    except Exception:
        return False


def public_media_origin() -> str:
    """Configured public origin used for provider-facing media URLs.

    The request ``Host`` header is never used for this: ``ALLOWED_HOSTS`` is
    ``['*']`` in this project, so a request Host could point at a loopback or
    private address.  Only an explicitly configured public origin is used,
    and the result is still validated with :func:`is_safe_external_http_url`.
    """
    for name in ("PUBLIC_MEDIA_ORIGIN", "FRONTEND_URL"):
        value = str(getattr(settings, name, "") or "").strip()
        if value:
            return value.rstrip("/")
    return ""


def build_public_media_url(relative_path: str) -> str:
    """Absolute URL for a media path on the configured public origin.

    Returns an empty string when no public origin is configured.  An already
    absolute URL is returned unchanged; the caller must still validate it
    with :func:`is_safe_external_http_url`.
    """
    raw = str(relative_path or "").strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    base = public_media_origin()
    if not base:
        return ""
    return f"{base}/{raw.lstrip('/')}"


def _provider_config():
    cfg = _cfg()
    providers = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
    def g(key, envs, url_key=None, model_key=None):
        p = providers.get(key) if isinstance(providers.get(key), dict) else {}
        api_key = str(p.get("api_key") or p.get("key") or "").strip()
        if not api_key:
            for e in envs:
                api_key = _env(e)
                if api_key:
                    break
        base_url = str(p.get("base_url") or p.get("url") or (cfg.get(url_key) if url_key else "") or "").strip()
        model = str(p.get("model") or (cfg.get(model_key) if model_key else "") or "").strip()
        enabled = bool(p.get("enabled", True))
        return {"api_key": api_key, "base_url": base_url, "model": model, "enabled": enabled}

    meshy = g("meshy", ["MESHY_API_KEY", "MESHY_KEY"])
    if not meshy["base_url"]:
        meshy["base_url"] = _env("MESHY_BASE_URL", "https://api.meshy.ai")
    tripo = g("tripo", ["TRIPO_API_KEY", "TRIPO3D_API_KEY", "TRIPO_KEY"])
    if not tripo["base_url"]:
        tripo["base_url"] = _env("TRIPO_BASE_URL", "https://api.tripo3d.ai/v2")
    generic = g("generic", ["SCENE_3D_API_KEY", "TEXT_TO_3D_API_KEY", "IMAGE_TO_3D_API_KEY"])
    if not generic["base_url"]:
        generic["base_url"] = _env("SCENE_3D_BASE_URL", "")
    return {"meshy": meshy, "tripo": tripo, "generic": generic}


def _http_json(method: str, url: str, headers: Optional[dict] = None, payload: Any = None, timeout: int = 60) -> Tuple[int, Any, str]:
    data = None
    req_headers = {"Accept": "application/json", "User-Agent": "EMOG-SceneGeneration/1.0"}
    if headers:
        req_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
        data = body
    req = urlrequest.Request(url=url, data=data, headers=req_headers, method=method.upper())
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read() or b""
            text = raw.decode("utf-8", errors="replace")
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "json" in ctype:
                try:
                    return resp.status, json.loads(text or "null"), text
                except Exception:
                    return resp.status, None, text
            try:
                return resp.status, json.loads(text), text
            except Exception:
                return resp.status, None, text
    except HTTPError as e:
        try:
            raw = e.read() or b""
            text = raw.decode("utf-8", errors="replace")
        except Exception:
            text = str(e)
        try:
            return e.code, json.loads(text), text
        except Exception:
            return e.code, None, text
    except URLError as e:
        return 0, None, str(e)
    except Exception as e:
        return 0, None, f"{type(e).__name__}: {e}"


def _download_to_media(url: str, user, scene, base_name="external_model") -> Optional[str]:
    """Download remote model/image to SceneAsset and return asset id string."""
    if not url:
        return None
    if not is_safe_external_http_url(url):
        logger.warning("Blocked unsafe 3D download URL: %s", url)
        return None
    try:
        req = urlrequest.Request(str(url).strip(), headers={"User-Agent": "EMOG-SceneGeneration/1.0"})
        with urlrequest.urlopen(req, timeout=120) as resp:
            final_url = resp.geturl()
            if not is_safe_external_http_url(final_url):
                logger.warning("Blocked unsafe 3D download redirect: %s -> %s", url, final_url)
                return None
            content = resp.read(60 * 1024 * 1024 + 1) or b""
            ctype = (resp.headers.get("Content-Type") or "").lower()
    except Exception as exc:
        logger.warning("External 3D download failed: %s", exc)
        return None
    if len(content) > 60 * 1024 * 1024:
        logger.warning("Blocked oversized 3D download: %s", url)
        return None
    if not content:
        return None
    ext = ".glb"
    if "gltf" in ctype or url.lower().endswith(".gltf"):
        ext = ".gltf"
    elif "zip" in ctype or url.lower().endswith(".zip"):
        ext = ".zip"
    elif "png" in ctype:
        ext = ".png"
    elif "jpg" in ctype or "jpeg" in ctype:
        ext = ".jpg"
    try:
        from django.core.files.base import ContentFile
        from .models import SceneAsset
        safe = "".join(c for c in (base_name or "model") if c.isalnum() or c in ("-","_"))[:40] or "model"
        filename = f"{safe}-{uuid.uuid4().hex[:8]}{ext}"
        ftype = "gltf" if ext in (".glb", ".gltf") else ("image" if ext in (".png", ".jpg", ".jpeg", ".webp") else "other")
        asset = SceneAsset(user=user, scene=scene, name=base_name or "External 3D", file_type=ftype, metadata={"source_url": url, "external": True})
        asset.file.save(filename, ContentFile(content), save=True)
        return str(asset.id)
    except Exception as exc:
        logger.warning("External 3D asset save failed: %s", exc)
        return None


def get_provider_info():
    """Studio/API için provider bilgisi (async job + gerçek/hook durum)."""
    pcfg = _provider_config()
    providers = [
        {
            "id": "procedural",
            "name": "Procedural (yerleşik)",
            "available": True,
            "modes": ["procedural", "text_to_3d"],
            "async_jobs": True,
            "note": "Sınıf tabanlı/öğrenilmiş üretim ve yerleştirme.",
        },
        {
            "id": "meshy",
            "name": "Meshy (API)",
            "available": bool(pcfg["meshy"]["api_key"] and pcfg["meshy"]["enabled"]),
            "modes": ["text_to_3d", "image_to_3d"],
            "async_jobs": True,
            "note": "MESHY_API_KEY ile etkinleşir." if not pcfg["meshy"]["api_key"] else "Yapılandırıldı.",
        },
        {
            "id": "tripo",
            "name": "Tripo3D (API)",
            "available": bool(pcfg["tripo"]["api_key"] and pcfg["tripo"]["enabled"]),
            "modes": ["text_to_3d", "image_to_3d"],
            "async_jobs": True,
            "note": "TRIPO_API_KEY ile etkinleşir." if not pcfg["tripo"]["api_key"] else "Yapılandırıldı.",
        },
        {
            "id": "external_text_to_3d",
            "name": "Generic External Text-to-3D",
            "available": bool(pcfg["generic"]["api_key"] and pcfg["generic"]["base_url"] and pcfg["generic"]["enabled"]),
            "modes": ["text_to_3d"],
            "async_jobs": True,
            "note": "SCENE_3D_API_KEY + SCENE_3D_BASE_URL ile etkinleşir." if not (pcfg["generic"]["api_key"] and pcfg["generic"]["base_url"]) else "Yapılandırıldı.",
        },
        {
            "id": "external_image_to_3d",
            "name": "Generic External Image-to-3D",
            "available": bool(pcfg["generic"]["api_key"] and pcfg["generic"]["base_url"] and pcfg["generic"]["enabled"]),
            "modes": ["image_to_3d"],
            "async_jobs": True,
            "note": "SCENE_3D_API_KEY + SCENE_3D_BASE_URL ile etkinleşir." if not (pcfg["generic"]["api_key"] and pcfg["generic"]["base_url"]) else "Yapılandırıldı.",
        },
    ]
    return {
        "ok": True,
        "providers": providers,
        "consistency": {"locked_fields_respected": True, "stable_id_preserved": True},
    }


def _serialize_job(job, request=None):
    asset_url = ""
    try:
        if job.output_asset and job.output_asset.file:
            asset_url = job.output_asset.file.url
            if request is not None:
                asset_url = request.build_absolute_uri(asset_url)
    except Exception:
        asset_url = ""
    return {
        "id": str(job.id),
        "status": job.status,
        "progress": int(job.progress or 0),
        "provider": job.provider,
        "mode": job.mode,
        "prompt": job.prompt or "",
        "input_path": job.input_path or "",
        "scene_id": str(job.scene_id) if job.scene_id else None,
        "entity_class_id": str(job.entity_class_id) if job.entity_class_id else None,
        "output_asset_id": str(job.output_asset_id) if job.output_asset_id else None,
        "output_asset_url": asset_url,
        "output_node_id": str(job.output_node_id) if job.output_node_id else None,
        "parameters": job.parameters or {},
        "result": job.result or {},
        "error": job.error or "",
        "consistency": job.consistency or {},
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def create_generation_job(
    user,
    scene=None,
    entity_class=None,
    provider="procedural",
    mode="procedural",
    prompt="",
    input_path="",
    parameters=None,
    consistency=None,
    name=None,
):
    from .models import SceneGenerationJob
    parameters = parameters or {}
    consistency = copy.deepcopy(consistency or {})
    if entity_class and not consistency:
        tpl = (entity_class.components_template or {}) if getattr(entity_class, "components_template", None) else {}
        ident = (tpl.get("identity") or {}) if isinstance(tpl, dict) else {}
        if isinstance(ident, dict):
            if ident.get("locked_fields"):
                consistency["locked_fields"] = list(ident.get("locked_fields") or [])
            if ident.get("stable_id"):
                consistency["stable_id"] = ident.get("stable_id")
    job = SceneGenerationJob.objects.create(
        user=user,
        scene=scene,
        entity_class=entity_class,
        provider=(provider or "procedural")[:32],
        mode=(mode or "procedural")[:32],
        prompt=(prompt or "")[:10000],
        input_path=(input_path or "")[:500],
        status="pending",
        progress=0,
        parameters=parameters,
        consistency=consistency,
        result={"name": (name or "")[:200]} if name else {},
    )
    return job


def provider_config_status(provider: str) -> dict:
    """Describe whether an external 3D provider can be used right now.

    The result is explicit so callers can surface a "not configured" status
    instead of pretending a conversion succeeded.
    """
    name = str(provider or "").strip().lower()
    if not name:
        return {
            "provider": "",
            "configured": False,
            "reason": "No 3D conversion provider was requested.",
        }
    if name == "procedural":
        return {
            "provider": name,
            "configured": False,
            "reason": (
                "The procedural provider cannot convert 2D images to 3D; "
                "configure an image-to-3D provider."
            ),
        }
    if name not in KNOWN_PROVIDERS:
        return {
            "provider": name,
            "configured": False,
            "reason": f"Unknown 3D provider: {name}",
        }

    pcfg = _provider_config()
    if name == "meshy":
        conf = pcfg["meshy"]
        missing = "MESHY_API_KEY"
    elif name == "tripo":
        conf = pcfg["tripo"]
        missing = "TRIPO_API_KEY"
    else:
        conf = pcfg["generic"]
        missing = "SCENE_3D_API_KEY + SCENE_3D_BASE_URL"

    if not conf.get("enabled"):
        return {
            "provider": name,
            "configured": False,
            "reason": f"Provider '{name}' is disabled by configuration.",
        }
    if not conf.get("api_key"):
        return {
            "provider": name,
            "configured": False,
            "reason": (
                f"Provider '{name}' is not configured ({missing} is missing)."
            ),
        }
    if name not in ("meshy", "tripo") and not conf.get("base_url"):
        return {
            "provider": name,
            "configured": False,
            "reason": (
                f"Provider '{name}' is not configured ({missing} is missing)."
            ),
        }
    return {"provider": name, "configured": True, "reason": ""}


def _entity_locked_fields(entity) -> list:
    """Collect the identity locks of a canonical world entity."""
    locks = set()

    def _add(value):
        if isinstance(value, str):
            if value:
                locks.add(value)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                if item:
                    locks.add(str(item))

    _add(getattr(entity, "identity_lock", None))
    state = getattr(entity, "state", None)
    if isinstance(state, dict):
        identity = state.get("identity")
        if isinstance(identity, dict):
            _add(identity.get("locked_fields"))
    components = getattr(entity, "components", None)
    if isinstance(components, dict):
        identity = components.get("identity")
        if isinstance(identity, dict):
            _add(identity.get("locked_fields"))
    return sorted(locks)


def create_asset_conversion_job(
    user,
    *,
    scene=None,
    world_asset=None,
    entity=None,
    provider="",
    mode="image_to_3d",
    target="3d_model",
    prompt="",
    input_path="",
    parameters=None,
    consistency=None,
    name=None,
):
    """Create a tracked ``SceneGenerationJob`` for a world asset conversion.

    The job records the source asset/entity lineage in ``parameters``.  When no
    provider is requested, or the requested provider is not configured, the job
    is created in an explicit ``failed`` state with ``not_configured`` metadata
    instead of pretending a conversion happened.
    """
    provider_name = str(provider or "").strip().lower()
    mode_name = str(mode or "image_to_3d").strip().lower()
    target_name = str(target or "3d_model").strip().lower()

    if mode_name == "image_to_3d" and world_asset is not None:
        source_kind = str(getattr(world_asset, "kind", "") or "")
        if source_kind != "2d_image":
            raise ValueError(
                "image_to_3d requires a 2D image source asset; "
                f"got {source_kind or 'unknown'!r}."
            )

    params = dict(parameters or {})
    if world_asset is not None:
        params.setdefault("world_asset_id", str(world_asset.id))
        if world_asset.scene_asset_id:
            params.setdefault("source_scene_asset_id", str(world_asset.scene_asset_id))
    if entity is not None:
        params["world_entity_id"] = str(entity.id)
    elif world_asset is not None and world_asset.world_entity_id:
        params.setdefault(
            "world_entity_id", str(world_asset.world_entity_id)
        )
    params.setdefault("target", target_name)
    params.setdefault("conversion", True)

    cons = copy.deepcopy(consistency or {})
    if entity is not None:
        cons.setdefault("locked_fields", _entity_locked_fields(entity))

    asset_name = str(getattr(world_asset, "name", "") or "").strip()
    prompt_text = str(prompt or "").strip() or (
        f"Convert asset {asset_name or 'uploaded reference'} to 3D"
    )

    job = create_generation_job(
        user=user,
        scene=scene,
        entity_class=getattr(entity, "entity_class", None),
        provider=provider_name or "",
        mode=mode_name,
        prompt=prompt_text,
        input_path=input_path,
        parameters=params,
        consistency=cons,
        name=name or asset_name or "Asset conversion",
    )
    # ``create_generation_job`` normalizes an empty provider to "procedural".
    # Asset conversion jobs must keep the real (possibly empty) provider so an
    # unconfigured conversion is never mistaken for a procedural one.
    if (job.provider or "") != provider_name:
        job.provider = provider_name[:32]
        job.save(update_fields=["provider", "updated_at"])

    status = provider_config_status(provider_name)
    if not status["configured"]:
        job.status = "failed"
        job.progress = 100
        job.error = f"Asset conversion is not configured: {status['reason']}"
        job.result = {
            **(job.result or {}),
            "not_configured": True,
            "reason": status["reason"],
            "provider": provider_name,
            "mode": mode_name,
            "target": target_name,
        }
        job.finished_at = timezone.now()
        job.save()

    if world_asset is not None:
        world_asset.transform_job = job
        if status["configured"]:
            world_asset.status = "converting"
        world_asset.save(update_fields=["transform_job", "status", "updated_at"])

    if not status["configured"]:
        sync_asset_conversion_state(str(job.id))
        job.refresh_from_db()

    return job


def _derived_world_asset_id(job_id) -> str:
    """Deterministic primary key for the asset derived from a conversion job.

    A deterministic id gives the database a hard uniqueness guarantee: at
    most one derived asset can exist per conversion job, even when two
    syncs race.  A second, *distinct* conversion job of the same source
    still produces its own derived asset.
    """
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL, f"emog:film:asset-conversion:{job_id}"
        )
    )


def _conversion_record(job, **extra) -> dict:
    record = {
        "job_id": str(job.id),
        "provider": job.provider or "",
        "mode": job.mode,
        "status": job.status,
        "updated_at": timezone.now().isoformat(),
    }
    record.update(extra)
    return record


def _conversion_records(analysis) -> list:
    records = (analysis or {}).get("conversions")
    if not isinstance(records, list):
        return []
    return [record for record in records if isinstance(record, dict)]


def _record_for_job(analysis, job_id):
    """Return the conversion record that belongs to ``job_id`` (if any)."""
    for record in _conversion_records(analysis):
        if str(record.get("job_id")) == str(job_id):
            return record
    return None


def _upsert_conversion_record(analysis, record) -> list:
    """Replace the record of the same job, keeping the other jobs' records."""
    job_id = str(record.get("job_id"))
    records = [
        existing
        for existing in _conversion_records(analysis)
        if str(existing.get("job_id")) != job_id
    ]
    records.append(record)
    return records


def _create_derived_world_asset(job, source):
    """Create the derived 3D world asset that points back at its source."""
    from .models import WorldAsset

    lineage = [
        {
            "asset_id": str(source.id),
            "world_asset_id": str(source.id),
            "kind": source.kind,
            "name": source.name or "",
            "job_id": str(job.id),
            "relation": "converted_from",
        }
    ]
    return WorldAsset.objects.create(
        id=_derived_world_asset_id(job.id),
        project=source.project,
        world_entity=source.world_entity,
        scene_asset=job.output_asset,
        name=source.name or "Converted asset",
        kind="3d_model",
        source="generated",
        status="ready",
        analysis={
            "detected_kind": "3d_model",
            "conversion": {
                "job_id": str(job.id),
                "provider": job.provider or "",
                "mode": job.mode,
                "status": job.status,
                "source_asset_id": str(source.id),
            },
        },
        derived_from=lineage,
        transform_job=job,
    )


def _bind_primary_asset_to_entity(derived):
    """Point the bound world entity at the derived asset (canonical path)."""
    from .film_world import apply_world_entity_patch

    entity = derived.world_entity
    if entity is None:
        return None
    return apply_world_entity_patch(
        entity,
        {"model": {"primary_asset_id": str(derived.id)}},
        source="asset_convert",
        actor_user=derived.project.user,
    )


def _restore_provider_completed_state(job) -> None:
    """Restore the completed status of a job whose provider stage succeeded.

    A failed world-side sync marks the job as failed even though the
    provider output exists.  Retrying the sync has to restore the provider
    success first, otherwise the sync would keep taking the failure branch
    and the world state could never be applied.
    """
    if (
        job.status == "completed"
        and not job.error
        and int(job.progress or 0) >= 100
    ):
        return
    job.status = "completed"
    job.progress = 100
    job.error = ""
    job.save(update_fields=["status", "progress", "error", "updated_at"])


def _set_job_sync_state(job, state, *, error="", derived_asset_id=None) -> None:
    """Record the world-side sync state on the job row.

    ``state`` is ``"applied"`` or ``"failed"``.  A failed sync is explicit
    and retryable: the job is never left reporting a successful conversion
    while the world state was not applied.
    """
    result = dict(job.result or {})
    sync_info = {
        "status": state,
        "updated_at": timezone.now().isoformat(),
    }
    if derived_asset_id:
        sync_info["derived_asset_id"] = str(derived_asset_id)
    if error:
        sync_info["error"] = str(error)
    result["world_sync"] = sync_info
    job.result = result
    if state == "applied":
        # The provider work succeeded; only the world-side application was
        # missing.  A retry therefore restores the completed status.
        if job.status == "failed" and job.output_asset_id:
            job.status = "completed"
            job.progress = 100
        # The world state is applied again, so a previous sync error is
        # stale and must not keep the job looking broken.
        job.error = ""
    else:
        job.status = "failed"
        job.progress = 100
        job.error = str(error or job.error or "Asset conversion sync failed.")
        job.finished_at = job.finished_at or timezone.now()
    job.save(
        update_fields=[
            "result",
            "status",
            "progress",
            "error",
            "finished_at",
            "updated_at",
        ]
    )


def _mark_asset_conversion_sync_failure(job_id, exc) -> None:
    """Record an explicit, retryable failure for a failed world-side sync."""
    from .models import SceneGenerationJob, WorldAsset

    message = f"Asset conversion sync failed: {type(exc).__name__}: {exc}"
    try:
        job = SceneGenerationJob.objects.get(id=job_id)
    except Exception:
        return

    # A concurrent attempt may already have applied the world state.  In
    # that case the conversion is not failed.
    try:
        if WorldAsset.objects.filter(id=_derived_world_asset_id(job_id)).exists():
            return
    except Exception:
        pass

    try:
        _set_job_sync_state(job, "failed", error=message)
    except Exception:
        logger.exception("Could not persist sync failure for job %s", job_id)

    source_id = (job.parameters or {}).get("world_asset_id")
    if not source_id:
        return
    try:
        source = WorldAsset.objects.filter(id=source_id).first()
    except Exception:
        source = None
    if source is None:
        return
    try:
        analysis = dict(source.analysis or {})
        record = _conversion_record(job, error=message, sync_failed=True)
        previous = analysis.get("conversion")
        if isinstance(previous, dict):
            record = {**previous, **record}
        analysis["conversion"] = record
        analysis["conversions"] = _upsert_conversion_record(analysis, record)
        source.analysis = analysis
        source.status = "failed"
        source.save(update_fields=["analysis", "status", "updated_at"])
    except Exception:
        logger.exception("Could not persist sync failure for asset of job %s", job_id)


def _sync_asset_conversion_state_once(job_id):
    """Single attempt of the world-side conversion sync (atomic)."""
    from .models import SceneGenerationJob, WorldAsset

    try:
        job = SceneGenerationJob.objects.get(id=job_id)
    except SceneGenerationJob.DoesNotExist:
        return None
    except (ValueError, TypeError):
        return None

    params = job.parameters or {}
    source_id = params.get("world_asset_id")
    if not source_id:
        return None
    try:
        source = WorldAsset.objects.filter(id=source_id).first()
    except (ValueError, TypeError):
        return None
    if source is None:
        return None

    # The job must belong to the owner of the source project.  Otherwise a
    # crafted job parameter could write into another user's world state.
    owner_id = getattr(source.project, "user_id", None)
    if job.user_id != owner_id:
        logger.warning(
            "Rejected asset conversion sync for job %s: source asset %s is owned by another user",
            job.id,
            source.id,
        )
        return None

    with transaction.atomic():
        # Row locks make the check-then-apply sequence safe on databases that
        # support them; the deterministic derived-asset id is the hard
        # uniqueness guarantee everywhere else.
        job = SceneGenerationJob.objects.select_for_update().get(id=job.id)
        source = WorldAsset.objects.select_for_update().get(id=source.id)
        analysis = dict(source.analysis or {})

        if not job.output_asset_id:
            # The provider stage produced no output: the conversion itself
            # failed (not configured, provider error, ...).  There is
            # nothing to apply to the world state.
            record = _conversion_record(job)
            record["error"] = job.error or "Asset conversion failed."
            record["not_configured"] = bool(
                (job.result or {}).get("not_configured")
            )
            analysis["conversion"] = record
            analysis["conversions"] = _upsert_conversion_record(analysis, record)
            source.analysis = analysis
            source.status = "failed"
            if (
                source.transform_job_id is None
                or str(source.transform_job_id) == str(job.id)
            ):
                source.transform_job = job
            source.save(
                update_fields=["analysis", "status", "transform_job", "updated_at"]
            )
            _set_job_sync_state(
                job, "failed", error=record["error"]
            )
            return None

        # The provider stage succeeded (it produced the output asset).  A
        # previous world-side sync may have marked the job as failed; the
        # provider success is restored so that a retry applies the world
        # state again instead of taking the failure branch forever.
        _restore_provider_completed_state(job)

        # Idempotency is scoped to *this* job: a previous conversion of the
        # same source must never be mistaken for this job's result.
        existing_record = _record_for_job(analysis, job.id)
        if existing_record and existing_record.get("derived_asset_id"):
            existing = WorldAsset.objects.filter(
                id=existing_record["derived_asset_id"]
            ).first()
            if existing is not None:
                # Already applied for this job: no second derived asset and
                # no second entity revision.
                _set_job_sync_state(
                    job, "applied", derived_asset_id=str(existing.id)
                )
                return existing

        derived_id = _derived_world_asset_id(job.id)
        derived = WorldAsset.objects.filter(id=derived_id).first()
        if derived is None:
            try:
                with transaction.atomic():
                    derived = _create_derived_world_asset(job, source)
            except IntegrityError:
                # A concurrent sync won the race.  Its transaction also
                # applied the world state, so the existing derived asset is
                # adopted without a second revision.
                derived = WorldAsset.objects.filter(id=derived_id).first()
                if derived is None:
                    raise
                source.refresh_from_db()
                record = _record_for_job(source.analysis or {}, job.id)
                if record is None:
                    record = _conversion_record(
                        job,
                        derived_asset_id=str(derived.id),
                        output_asset_id=str(job.output_asset_id),
                    )
                    analysis = dict(source.analysis or {})
                    analysis["conversion"] = record
                    analysis["conversions"] = _upsert_conversion_record(
                        analysis, record
                    )
                    source.analysis = analysis
                    source.status = "ready"
                    source.save(
                        update_fields=["analysis", "status", "updated_at"]
                    )
                _set_job_sync_state(
                    job, "applied", derived_asset_id=str(derived.id)
                )
                return derived
        else:
            # The derived asset already exists for this job (an earlier
            # attempt).  Re-applying the entity patch would create a
            # duplicate revision, so only the bookkeeping is refreshed.
            record = _conversion_record(
                job,
                derived_asset_id=str(derived.id),
                output_asset_id=str(job.output_asset_id),
            )
            analysis["conversion"] = record
            analysis["conversions"] = _upsert_conversion_record(analysis, record)
            source.analysis = analysis
            source.status = "ready"
            source.save(update_fields=["analysis", "status", "updated_at"])
            _set_job_sync_state(job, "applied", derived_asset_id=str(derived.id))
            return derived

        record = _conversion_record(
            job,
            derived_asset_id=str(derived.id),
            output_asset_id=str(job.output_asset_id),
        )
        analysis["conversion"] = record
        analysis["conversions"] = _upsert_conversion_record(analysis, record)
        source.analysis = analysis
        source.status = "ready"
        if (
            source.transform_job_id is None
            or str(source.transform_job_id) == str(job.id)
        ):
            source.transform_job = job
        source.save(
            update_fields=["analysis", "status", "transform_job", "updated_at"]
        )

        # The entity binding is part of the same transaction: if it fails,
        # the derived asset and the source state are rolled back as well and
        # the job is reported as failed (retryable), never as a success.
        _bind_primary_asset_to_entity(derived)

        _set_job_sync_state(job, "applied", derived_asset_id=str(derived.id))
        return derived


def sync_asset_conversion_state(job_id):
    """Apply the world-side result of a finished asset conversion job.

    A completed job creates the derived ``WorldAsset`` (with source->derived
    lineage) and updates the bound entity through
    ``film_world.apply_world_entity_patch(source="asset_convert")``.  A failed
    job records explicit error metadata on the source asset and never creates
    a derived asset.

    The whole application is atomic: the derived asset, the source state and
    the entity revision are written in a single transaction.  A failure is
    reported explicitly on the job (and stays retryable) instead of being
    swallowed.
    """
    last_error = None
    for attempt in range(8):
        try:
            return _sync_asset_conversion_state_once(job_id)
        except OperationalError as exc:
            # Transient lock contention (concurrent syncs): retry with a
            # jittered backoff.  An identical backoff would keep competing
            # syncs in lock-step, so they would keep colliding (for example
            # on SQLite's shared-cache table locks) instead of letting one
            # of them win and finish the work.
            last_error = exc
            delay = min(0.5, 0.05 * (2 ** attempt))
            time.sleep(random.uniform(0, delay))
        except Exception as exc:
            logger.exception("Asset conversion sync failed (%s)", job_id)
            _mark_asset_conversion_sync_failure(job_id, exc)
            return None
    logger.error(
        "Asset conversion sync failed after retries (%s): %s",
        job_id,
        last_error,
    )
    _mark_asset_conversion_sync_failure(job_id, last_error)
    return None


def run_asset_conversion_job(job_id, background=False):
    """Run an asset conversion job and apply its world-side result."""
    if background:
        return _run_asset_conversion_job_background(job_id)
    job = run_generation_job(job_id, background=False)
    try:
        sync_asset_conversion_state(str(job_id))
    except Exception:
        logger.exception("Asset conversion state sync failed (%s)", job_id)
    return job


def _run_asset_conversion_job_background(job_id):
    def _target():
        from django.db import close_old_connections

        try:
            run_asset_conversion_job(job_id, background=False)
        except Exception:
            logger.exception("Background asset conversion failed (%s)", job_id)
        finally:
            close_old_connections()

    thread = threading.Thread(
        target=_target, daemon=True, name=f"asset-conversion-{job_id}"
    )
    thread.start()
    return thread


def _resolve_or_create_entity_class(user, prompt: str, category: str = "other"):
    from .models import EntityClass
    from . import learned_models
    concept = (prompt or "").strip() or "Generated Object"
    name = concept[:200]
    ec = EntityClass.objects.filter(name__iexact=name).filter(user=user).first() or EntityClass.objects.filter(name__iexact=name, user__isnull=True).first()
    if ec is None:
        ec = EntityClass.objects.create(
            user=user,
            name=name,
            category=category or "other",
            description=f"Auto-created for 3D generation: {concept[:300]}",
            components_template={},
            skeleton_template={},
            render_template={},
            parameters={},
            is_system=False,
        )
    try:
        learned_models.research_and_apply_entity_class(ec, user=user, context={"source": "scene_generation_job"})
        ec.refresh_from_db()
    except Exception as exc:
        logger.warning("3D job research failed (%s): %s", ec.id, exc)
    return ec


def _run_procedural(job):
    from . import entity_system
    from . import learned_models
    params = copy.deepcopy(job.parameters or {})
    name = (job.result or {}).get("name") or (job.prompt or "Generated 3D")[:200]
    ec = job.entity_class

    if ec is None and (job.mode in ("procedural", "text_to_3d")) and (job.prompt or "").strip():
        ec = _resolve_or_create_entity_class(job.user, job.prompt, params.get("category") or "other")
        job.entity_class = ec
        job.save(update_fields=["entity_class", "updated_at"])

    if ec is not None:
        try:
            comp_empty = not isinstance(ec.components_template, dict) or not ec.components_template
            skel = ec.skeleton_template if isinstance(ec.skeleton_template, dict) else {}
            hier = (skel.get("hierarchy") or {}) if isinstance(skel, dict) else {}
            layers = hier.get("layers") if isinstance(hier, dict) else []
            if comp_empty and not layers:
                learned_models.research_and_apply_entity_class(ec, user=job.user, context={"source": "scene_generation_job_pre"})
                ec.refresh_from_db()
        except Exception:
            pass
        instance, asset, node = entity_system.instantiate_entity_class(
            ec,
            user=job.user,
            scene=job.scene,
            name=name or ec.name,
            parameters=params,
            place=bool(job.scene_id),
        )
        try:
            comps = copy.deepcopy(instance.components or {})
            ident = comps.get("identity") or {}
            locked = set((job.consistency or {}).get("locked_fields") or ident.get("locked_fields") or [])
            if (job.consistency or {}).get("stable_id"):
                ident["stable_id"] = job.consistency["stable_id"]
            if locked:
                ident["locked_fields"] = list(locked)
            comps["identity"] = ident
            instance.components = comps
            instance.save()
            if node:
                ncomps = copy.deepcopy(node.components or {})
                nident = ncomps.get("identity") or {}
                if ident.get("stable_id"):
                    nident["stable_id"] = ident["stable_id"]
                if locked:
                    nident["locked_fields"] = list(locked)
                ncomps["identity"] = nident
                node.components = ncomps
                node.save()
        except Exception:
            pass
        job.output_asset = asset
        job.output_node = node
        job.result = {
            **(job.result or {}),
            "instance_id": str(instance.id),
            "asset_id": str(asset.id) if asset else None,
            "node_id": str(node.id) if node else None,
            "class_id": str(ec.id),
            "provider": "procedural",
        }
        job.status = "completed"
        job.progress = 100
        return job

    from .models import EntityClass
    from . import entity_system
    tmp_class = EntityClass(
        name=name or "Generated",
        category="other",
        components_template={},
        skeleton_template={},
        render_template={"type": "box", "size": [1, 1, 1], "center": [0, 0.5, 0]},
        parameters={},
        is_system=False,
    )
    gltf = entity_system.generate_gltf_for_entity(tmp_class, instance_name=name or "Generated", params=params)
    asset = entity_system.write_gltf_asset(gltf, user=job.user, scene=job.scene, base_name=name or "generated")
    node = None
    if job.scene_id:
        from .models import SceneNode
        comps = {
            "identity": {"stable_id": (job.consistency or {}).get("stable_id") or str(uuid.uuid4()), "locked_fields": (job.consistency or {}).get("locked_fields") or [], "label": name},
            "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "mesh": {"asset_id": str(asset.id), "generated": True},
            "animation": entity_system.normalize_animation({}),
            "physics": entity_system.normalize_physics({}),
        }
        node = SceneNode.objects.create(scene=job.scene, asset=asset, name=name or "Generated", node_type="mesh", components=comps, visible=True)
    job.output_asset = asset
    job.output_node = node
    job.result = {**(job.result or {}), "asset_id": str(asset.id), "node_id": str(node.id) if node else None, "provider": "procedural", "fallback": True}
    job.status = "completed"
    job.progress = 100
    return job


def _require_public_image_input(job) -> str:
    """Require a readable, publicly reachable 2D source for image_to_3d.

    An ``image_to_3d`` job must never silently fall back to text-to-3D: that
    would report a successful "conversion" although the source image was
    never used.  The URL is validated with the shared SSRF guard so a
    provider is never asked to fetch a loopback/private address.
    """
    url = str(getattr(job, "input_path", "") or "").strip()
    if not url:
        raise RuntimeError(
            "image_to_3d requires a readable 2D source image; the job input "
            "URL is empty."
        )
    if not (url.startswith("http://") or url.startswith("https://")):
        raise RuntimeError(
            "image_to_3d requires an http(s) source image URL."
        )
    if not is_safe_external_http_url(url):
        raise RuntimeError(
            "image_to_3d requires a publicly reachable http(s) source image URL."
        )
    return url


def _run_meshy(job, conf) -> None:
    """Meshy Text-to-3D basic integration. Polls until completion or timeout."""
    from . import entity_system
    base = (conf.get("base_url") or "https://api.meshy.ai").rstrip("/")
    key = conf.get("api_key")
    headers = {"Authorization": f"Bearer {key}"}
    prompt = job.prompt or "a 3d object"
    if job.mode == "image_to_3d":
        # Branch on the mode alone: an image job without a usable source URL
        # must fail explicitly instead of degrading into a text-to-3D call.
        source_url = _require_public_image_input(job)
        payload = {"image_url": source_url, "enable_pbr": True}
        endpoint = f"{base}/openapi/v1/image-to-3d"
    else:
        payload = {"mode": "preview", "prompt": prompt, "art_style": "realistic", "negative_prompt": "low quality"}
        endpoint = f"{base}/openapi/v2/text-to-3d"
    code, data, text = _http_json("POST", endpoint, headers=headers, payload=payload, timeout=60)
    task_id = data.get("result") if isinstance(data, dict) else None
    if code not in (200, 201, 202) or not task_id:
        raise RuntimeError(f"Meshy create failed ({code}): {text[:300]}")
    job.result = {**(job.result or {}), "provider": "meshy", "task_id": task_id}
    job.progress = 20
    job.save(update_fields=["result", "progress", "updated_at"])
    model_url = None
    poll_endpoint = f"{base}/openapi/v2/text-to-3d/{task_id}" if "text-to-3d" in endpoint else f"{base}/openapi/v1/image-to-3d/{task_id}"
    for _ in range(120):
        time.sleep(5)
        code, data, text = _http_json("GET", poll_endpoint, headers=headers, timeout=60)
        if not isinstance(data, dict):
            continue
        status = str(data.get("status") or "").upper()
        prog = data.get("progress")
        try:
            job.progress = max(job.progress, min(95, int(20 + float(prog or 0) * 0.7)))
        except Exception:
            job.progress = min(95, job.progress + 1)
        job.save(update_fields=["progress", "updated_at"])
        if status in ("SUCCEEDED", "SUCCESS", "COMPLETED"):
            model_urls = data.get("model_urls") or {}
            model_url = model_urls.get("glb") or model_urls.get("gltf") or model_urls.get("fbx") or data.get("thumbnail_url")
            job.result = {**(job.result or {}), "meshy": {"status": status, "model_urls": model_urls, "thumbnail_url": data.get("thumbnail_url")}}
            break
        if status in ("FAILED", "EXPIRED", "CANCELED"):
            raise RuntimeError(f"Meshy task failed: {status} {text[:200]}")
    if not model_url:
        raise RuntimeError("Meshy task timeout or no model URL returned")
    asset_id = _download_to_media(model_url, job.user, job.scene, base_name=(job.prompt or "meshy_model")[:40])
    if not asset_id:
        raise RuntimeError("Meshy model download/save failed")
    from .models import SceneAsset, SceneNode
    asset = SceneAsset.objects.filter(id=asset_id).first()
    node = None
    if job.scene_id and asset:
        comps = {
            "identity": {"stable_id": (job.consistency or {}).get("stable_id") or str(uuid.uuid4()), "locked_fields": (job.consistency or {}).get("locked_fields") or [], "label": (job.prompt or "Meshy Model")[:120]},
            "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "mesh": {"asset_id": str(asset.id), "generated": True, "external": True, "provider": "meshy"},
            "animation": entity_system.normalize_animation({}),
            "physics": entity_system.normalize_physics({}),
        }
        node = SceneNode.objects.create(scene=job.scene, asset=asset, name=(job.prompt or "Meshy Model")[:120], node_type="mesh", components=comps, visible=True)
    job.output_asset = asset
    job.output_node = node
    job.status = "completed"
    job.progress = 100


def _run_tripo(job, conf) -> None:
    """Tripo3D basic integration (task create + poll)."""
    from . import entity_system
    base = (conf.get("base_url") or "https://api.tripo3d.ai/v2").rstrip("/")
    key = conf.get("api_key")
    headers = {"Authorization": f"Bearer {key}"}
    prompt = job.prompt or "a 3d object"
    if job.mode == "image_to_3d":
        source_url = _require_public_image_input(job)
        payload = {"type": "image_to_model", "file": {"type": "url", "url": source_url}}
    else:
        payload = {"type": "text_to_model", "prompt": prompt}
    code, data, text = _http_json("POST", f"{base}/openapi/task", headers=headers, payload=payload, timeout=60)
    task_id = None
    if isinstance(data, dict):
        task_id = (data.get("data") or {}).get("task_id") or data.get("task_id")
    if code not in (200, 201, 202) or not task_id:
        raise RuntimeError(f"Tripo create failed ({code}): {text[:300]}")
    job.result = {**(job.result or {}), "provider": "tripo", "task_id": task_id}
    job.progress = 20
    job.save(update_fields=["result", "progress", "updated_at"])
    model_url = None
    for _ in range(120):
        time.sleep(5)
        code, data, text = _http_json("GET", f"{base}/openapi/task/{task_id}", headers=headers, timeout=60)
        if not isinstance(data, dict):
            continue
        d = data.get("data") or data
        status = str(d.get("status") or "").lower()
        prog = d.get("progress")
        try:
            job.progress = max(job.progress, min(95, int(20 + float(prog or 0) * 0.7)))
        except Exception:
            job.progress = min(95, job.progress + 1)
        job.save(update_fields=["progress", "updated_at"])
        if status in ("success", "succeeded", "completed", "done"):
            out = d.get("output") or {}
            model_url = out.get("pbr_model") or out.get("model") or out.get("base_model") or out.get("glb")
            if isinstance(model_url, dict):
                model_url = model_url.get("url") or model_url.get("path")
            job.result = {**(job.result or {}), "tripo": d}
            break
        if status in ("failed", "cancelled", "canceled", "error"):
            raise RuntimeError(f"Tripo task failed: {status} {text[:200]}")
    if not model_url:
        raise RuntimeError("Tripo task timeout or no model URL returned")
    asset_id = _download_to_media(str(model_url), job.user, job.scene, base_name=(job.prompt or "tripo_model")[:40])
    if not asset_id:
        raise RuntimeError("Tripo model download/save failed")
    from .models import SceneAsset, SceneNode
    asset = SceneAsset.objects.filter(id=asset_id).first()
    node = None
    if job.scene_id and asset:
        comps = {
            "identity": {"stable_id": (job.consistency or {}).get("stable_id") or str(uuid.uuid4()), "locked_fields": (job.consistency or {}).get("locked_fields") or [], "label": (job.prompt or "Tripo Model")[:120]},
            "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "mesh": {"asset_id": str(asset.id), "generated": True, "external": True, "provider": "tripo"},
            "animation": entity_system.normalize_animation({}),
            "physics": entity_system.normalize_physics({}),
        }
        node = SceneNode.objects.create(scene=job.scene, asset=asset, name=(job.prompt or "Tripo Model")[:120], node_type="mesh", components=comps, visible=True)
    job.output_asset = asset
    job.output_node = node
    job.status = "completed"
    job.progress = 100


def _run_generic_external(job, conf) -> None:
    """Generic external provider: POST {base_url}/generate then optional poll/download."""
    from . import entity_system
    base = (conf.get("base_url") or "").rstrip("/")
    key = conf.get("api_key") or ""
    if not base or not key:
        raise RuntimeError("Generic external 3D provider yapılandırılmadı (SCENE_3D_API_KEY + SCENE_3D_BASE_URL).")
    headers = {"Authorization": f"Bearer {key}"}
    if job.mode == "image_to_3d":
        # An image job without a usable source URL must fail explicitly.
        _require_public_image_input(job)
    payload = {
        "mode": job.mode,
        "prompt": job.prompt,
        "input_path": job.input_path,
        "parameters": job.parameters or {},
    }
    code, data, text = _http_json("POST", f"{base}/generate", headers=headers, payload=payload, timeout=90)
    if code not in (200, 201, 202):
        raise RuntimeError(f"External provider create failed ({code}): {text[:300]}")
    if not isinstance(data, dict):
        data = {}
    model_url = data.get("model_url") or data.get("output_url") or data.get("url")
    task_id = data.get("task_id") or data.get("id")
    if not model_url and task_id:
        status_url = data.get("status_url") or f"{base}/tasks/{task_id}"
        for _ in range(120):
            time.sleep(5)
            c2, d2, t2 = _http_json("GET", status_url, headers=headers, timeout=60)
            if isinstance(d2, dict):
                st = str(d2.get("status") or "").lower()
                model_url = d2.get("model_url") or d2.get("output_url") or ((d2.get("result") or {}).get("url") if isinstance(d2.get("result"), dict) else None)
                if st in ("completed", "success", "succeeded", "done") and model_url:
                    data = d2
                    break
                if st in ("failed", "error", "canceled"):
                    raise RuntimeError(f"External provider task failed: {t2[:200]}")
    if not model_url:
        raise RuntimeError("External provider did not return a model URL.")
    asset_id = _download_to_media(str(model_url), job.user, job.scene, base_name=(job.prompt or "external_model")[:40])
    if not asset_id:
        raise RuntimeError("External model download/save failed")
    from .models import SceneAsset, SceneNode
    asset = SceneAsset.objects.filter(id=asset_id).first()
    node = None
    if job.scene_id and asset:
        comps = {
            "identity": {"stable_id": (job.consistency or {}).get("stable_id") or str(uuid.uuid4()), "locked_fields": (job.consistency or {}).get("locked_fields") or [], "label": (job.prompt or "External Model")[:120]},
            "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "mesh": {"asset_id": str(asset.id), "generated": True, "external": True, "provider": job.provider},
            "animation": entity_system.normalize_animation({}),
            "physics": entity_system.normalize_physics({}),
        }
        node = SceneNode.objects.create(scene=job.scene, asset=asset, name=(job.prompt or "External Model")[:120], node_type="mesh", components=comps, visible=True)
    job.output_asset = asset
    job.output_node = node
    job.status = "completed"
    job.progress = 100
    job.result = {**(job.result or {}), "external": data}


def _mark_not_configured(job, reason: str) -> None:
    """Record an explicit "provider not configured" marker on a job."""
    job.result = {
        **(job.result or {}),
        "not_configured": True,
        "reason": str(reason or ""),
    }
    try:
        job.save(update_fields=["result", "updated_at"])
    except Exception:
        logger.warning("Could not persist not_configured marker for job %s", job.id)


def _run_impl(job_id):
    from .models import SceneGenerationJob
    job = SceneGenerationJob.objects.select_related("scene", "entity_class", "user").get(id=job_id)
    params = job.parameters or {}
    is_conversion_job = bool(params.get("world_asset_id"))
    if is_conversion_job and job.output_asset_id:
        # The provider already produced an output for this job.  Running it
        # again would create a second provider output and orphan the first,
        # so only the (idempotent) world-side sync is applied.  This keeps
        # unrelated Studio job semantics unchanged.
        logger.info(
            "Conversion job %s already produced an output; skipping the "
            "provider call and re-applying the world state.",
            job.id,
        )
        sync_asset_conversion_state(str(job.id))
        job.refresh_from_db()
        return job
    if is_conversion_job:
        # Claim the job for execution.  Only one runner may execute a
        # conversion job, so two concurrent runs cannot produce two provider
        # outputs for the same job.  This is scoped to conversion jobs;
        # unrelated Studio job semantics are unchanged.
        claimed = SceneGenerationJob.objects.filter(id=job.id).filter(
            status__in=("pending", "queued", "failed")
        ).update(
            status="running",
            progress=5,
            started_at=timezone.now(),
            error="",
            updated_at=timezone.now(),
        )
        if not claimed:
            logger.info(
                "Conversion job %s is already claimed or finished; skipping "
                "this run.",
                job.id,
            )
            job.refresh_from_db()
            return job
        job.refresh_from_db()
    else:
        job.status = "running"
        job.progress = 5
        job.started_at = timezone.now()
        job.error = ""
        job.save(
            update_fields=["status", "progress", "started_at", "error", "updated_at"]
        )
    try:
        provider = (job.provider or "procedural").lower()
        pcfg = _provider_config()
        if provider == "procedural":
            if job.mode == "image_to_3d":
                # The procedural provider cannot turn an image into a 3D
                # model.  Failing explicitly avoids a fake "converted" asset.
                raise RuntimeError(
                    "The procedural provider cannot convert 2D images to 3D; "
                    "configure an image-to-3D provider (meshy/tripo/generic)."
                )
            job = _run_procedural(job)
        elif provider == "meshy":
            if not (pcfg["meshy"]["api_key"] and pcfg["meshy"]["enabled"]):
                _mark_not_configured(job, "Meshy API anahtarı yapılandırılmadı (MESHY_API_KEY).")
                raise RuntimeError("Meshy API anahtarı yapılandırılmadı (MESHY_API_KEY).")
            _run_meshy(job, pcfg["meshy"])
        elif provider == "tripo":
            if not (pcfg["tripo"]["api_key"] and pcfg["tripo"]["enabled"]):
                _mark_not_configured(job, "Tripo API anahtarı yapılandırılmadı (TRIPO_API_KEY).")
                raise RuntimeError("Tripo API anahtarı yapılandırılmadı (TRIPO_API_KEY).")
            _run_tripo(job, pcfg["tripo"])
        elif provider in ("external_text_to_3d", "external_image_to_3d", "generic"):
            if not (pcfg["generic"]["api_key"] and pcfg["generic"]["base_url"] and pcfg["generic"]["enabled"]):
                _mark_not_configured(job, "Generic external 3D provider yapılandırılmadı (SCENE_3D_API_KEY + SCENE_3D_BASE_URL).")
                raise RuntimeError("Generic external 3D provider yapılandırılmadı (SCENE_3D_API_KEY + SCENE_3D_BASE_URL).")
            _run_generic_external(job, pcfg["generic"])
        else:
            if job.mode == "image_to_3d":
                raise RuntimeError(
                    f"Unknown 3D provider for image_to_3d: {provider!r}; "
                    "configure an image-to-3D provider (meshy/tripo/generic)."
                )
            job.provider = "procedural"
            job = _run_procedural(job)
        if job.status not in ("completed", "failed"):
            job.status = "completed"
            job.progress = 100
    except Exception as exc:
        logger.exception("3D generation job failed (%s)", job_id)
        job.status = "failed"
        job.progress = 100
        job.error = f"{type(exc).__name__}: {exc}"
    job.finished_at = timezone.now()
    job.save()
    # Film asset conversion jobs carry their world-side lineage in
    # ``parameters``.  Applying it here keeps the contract identical for
    # every execution path (film endpoint, Studio run endpoint, worker).
    try:
        if (job.parameters or {}).get("world_asset_id"):
            sync_asset_conversion_state(str(job.id))
            job.refresh_from_db()
    except Exception:
        logger.exception("Asset conversion state sync failed (%s)", job_id)
    return job


def run_generation_job(job_id, background=False):
    if background:
        return run_generation_job_background(job_id)
    try:
        return _run_impl(job_id)
    except Exception:
        try:
            from .models import SceneGenerationJob
            job = SceneGenerationJob.objects.get(id=job_id)
            if job.status not in ("completed", "failed"):
                job.status = "failed"
                job.error = job.error or "Job execution failed"
                job.finished_at = timezone.now()
                job.save()
            return job
        except Exception:
            raise


def run_generation_job_background(job_id):
    t = threading.Thread(target=run_generation_job, args=(job_id, False), daemon=True)
    t.start()
    return t


def serialize_job(job, request=None):
    return _serialize_job(job, request=request)