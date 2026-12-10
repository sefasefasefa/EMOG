"""Hazır storyboard'ları Rust motorunda üreten video sağlayıcısı."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from agent_app import video_generation as _video_generation
from agent_app.storyboard.client import EngineClient
from agent_app.storyboard.client import EngineMisconfigured
from agent_app.storyboard.client import EngineUnavailable
from agent_app.storyboard.planner import plan_storyboard
from agent_app.storyboard.schema import StoryboardError, validate_storyboard


VideoProvider = _video_generation.VideoProvider
VideoProviderNotConfigured = _video_generation.VideoProviderNotConfigured
HEALTH_TIMEOUT = 2.0
HEALTH_CACHE_TTL = 5.0
POLL_INTERVAL = 2.0
RENDER_TIMEOUT = 900.0

# available_providers() her seferinde yeni örnek oluşturduğu için önbellek
# örnekte değil, bütün sağlayıcı örneklerinin paylaştığı modülde tutulur.
_health_cache: dict[tuple[str, str], tuple[float, bool, str | None]] = {}
_health_cache_lock = threading.Lock()


class StoryboardProvider(VideoProvider):
    name = "storyboard"
    display_name = "EMOG Storyboard"

    @classmethod
    def reset_health_cache(cls) -> None:
        with _health_cache_lock:
            _health_cache.clear()

    def _client(self) -> EngineClient:
        return EngineClient(
            base_url=self.config.get("storyboard_engine_url"),
            token=self.config.get("storyboard_engine_token"),
            timeout=self.config.get("storyboard_timeout", 30.0),
            video_timeout=self.config.get("storyboard_video_timeout", 300.0),
        )

    def available(self) -> bool:
        """Kısa sağlık probunu beş saniyelik paylaşılan önbellekle kullan."""
        self.last_health_error: str | None = None
        try:
            # Probe her zaman HEALTH_TIMEOUT kullandığından storyboard_timeout anahtara dahil değildir.
            key = (
                str(self.config.get("storyboard_engine_url") or ""),
                str(self.config.get("storyboard_engine_token") or ""),
            )
            now = time.monotonic()
            with _health_cache_lock:
                cached = _health_cache.get(key)
                if cached is not None and now - cached[0] < HEALTH_CACHE_TTL:
                    self.last_health_error = cached[2]
                    return cached[1]
            try:
                health = self._client().health(timeout=HEALTH_TIMEOUT)
                result = bool(health.get("ok") and health.get("ffmpeg"))
                if not result:
                    self.last_health_error = (
                        "storyboard motoru sağlık probu başarısız: "
                        "motor veya ffmpeg kullanılamıyor"
                    )
            except EngineMisconfigured as exc:
                self.last_health_error = (
                    "storyboard motoru tokenı veya yapılandırması hatalı: "
                    f"{exc}"
                )
                result = False
            except EngineUnavailable as exc:
                self.last_health_error = (
                    f"storyboard motoru erişilebilir değil: {exc}"
                )
                result = False
            except Exception as exc:
                self.last_health_error = (
                    f"storyboard motoru sağlık probu başarısız: {exc}"
                )
                result = False
            with _health_cache_lock:
                _health_cache[key] = (
                    time.monotonic(),
                    result,
                    self.last_health_error,
                )
            return result
        except Exception as exc:
            self.last_health_error = (
                f"storyboard motoru sağlık probu başarısız: {exc}"
            )
            return False

    def generate(self, job) -> dict:
        meta = job.meta or {}
        prepared = meta.get("storyboard")
        if prepared is None:
            storyboard, plan_meta = plan_storyboard(
                prompt=job.prompt,
                duration=job.duration,
                user_script=meta.get("storyboard_script"),
                research=bool(meta.get("research")),
                style=meta.get("style") or "cinematic-2d",
            )
        else:
            storyboard = prepared
            plan_meta = meta.get("plan") or {}
        try:
            storyboard = validate_storyboard(storyboard)
        except StoryboardError as exc:
            raise VideoProviderNotConfigured(
                f"storyboard planı geçersiz: {exc}"
            ) from exc

        client = self._client()
        try:
            engine_job_id = client.render(
                storyboard,
                fps=job.fps or 24,
                width=job.width,
                height=job.height,
            )
            deadline = time.monotonic() + RENDER_TIMEOUT
            while True:
                state = client.status(engine_job_id)
                status = state.get("status")
                if status == "completed":
                    manifest = state.get("manifest") or {}
                    break
                if status == "failed":
                    error = state.get("error") or "bilinmeyen motor hatası"
                    raise RuntimeError(f"storyboard motoru üretimi başarısız: {error}")
                # Bilinmeyen durumlar da bilinçli olarak deadline'a kadar yoklanır.
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "storyboard motoru 900 saniye içinde üretimi tamamlamadı"
                    )
                time.sleep(POLL_INTERVAL)

            output = (_video_generation._output_dir() / f"{job.id}.mp4").resolve()
            client.fetch_video(engine_job_id, output)
        except (EngineUnavailable, EngineMisconfigured) as exc:
            raise VideoProviderNotConfigured(
                f"storyboard motoru erişilebilir değil: {exc}"
            ) from exc

        audio = manifest.get("audio")
        if not isinstance(audio, dict):
            audio = {"engine": "none", "enabled": False, "truncated": False}
        relative_output = str(
            Path(_video_generation._cfg().get("output_dir") or "videos")
            / f"{job.id}.mp4"
        )
        return {
            "provider": "storyboard",
            "output": str(output),
            "relative_output": relative_output,
            "renderer": manifest.get("renderer") or "storyboard-2d",
            "fps": manifest.get("fps") or job.fps or 24,
            "frames": manifest.get("frames") or 0,
            "duration": manifest.get("duration") or 0.0,
            "audio": audio,
            "storyboard": storyboard or {},
            "engine_job_id": engine_job_id,
            "plan": plan_meta,
        }

    def edit(self, job, instruction: str) -> dict:
        raise NotImplementedError(
            "storyboard motoru Faz 1'de düzenlemeyi desteklemiyor"
        )


# Doğrudan provider importu ile video_generation importu arasındaki döngüsel
# başlangıç sırasının ikisinde de kayıt eksik kalmasın.
_video_generation.PROVIDER_CLASSES["storyboard"] = StoryboardProvider
_video_generation.StoryboardProvider = StoryboardProvider
