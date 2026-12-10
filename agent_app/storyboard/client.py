"""Rust storyboard motorunun HTTP istemcisi."""

from __future__ import annotations

import tempfile
from pathlib import Path

import requests
from django.conf import settings


class EngineError(RuntimeError):
    """Motor bir isteği HTTP veya yanıt hatasıyla reddetti."""


class EngineUnavailable(EngineError):
    """Motora ağ üzerinden ulaşılamadı."""


class EngineMisconfigured(EngineError):
    """Motor yapılandırma hatası verdi (ör. 401/403 — yanlış token)."""


class EngineClient:
    """Storyboard motorunun sabit HTTP sözleşmesini çağır."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        video_timeout: float = 300.0,
    ):
        try:
            config = getattr(settings, "VIDEO_GENERATION", {}) or {}
        except Exception:
            config = {}
        if base_url is None:
            base_url = config.get("storyboard_engine_url")
        if token is None:
            token = config.get("storyboard_engine_token")
        self.base_url = str(base_url or "http://127.0.0.1:8787").rstrip("/")
        self.token = str(token or "")
        self.timeout = float(timeout)
        self.video_timeout = float(video_timeout)

    def _headers(self) -> dict[str, str]:
        return {"X-Engine-Token": self.token} if self.token else {}

    @staticmethod
    def _error_message(response: requests.Response) -> str:
        detail = ""
        try:
            payload = response.json()
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            detail = str(
                payload.get("error")
                or payload.get("detail")
                or payload.get("message")
                or ""
            )
        if not detail:
            detail = (response.text or "").strip()
        suffix = f": {detail}" if detail else ""
        return f"storyboard motoru HTTP {response.status_code}{suffix}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: float | None = None,
        health: bool = False,
        **kwargs,
    ) -> requests.Response:
        headers = {**kwargs.pop("headers", {}), **self._headers()}
        try:
            response = requests.request(
                method,
                f"{self.base_url}{path}",
                headers=headers,
                timeout=self.timeout if timeout is None else float(timeout),
                **kwargs,
            )
        except requests.RequestException as exc:
            raise EngineUnavailable(f"storyboard motoruna erişilemedi: {exc}") from exc
        if response.status_code >= 400:
            message = self._error_message(response)
            if response.status_code in (401, 403):
                raise EngineMisconfigured(message)
            if health:
                raise EngineUnavailable(message)
            raise EngineError(message)
        return response

    @staticmethod
    def _json(response: requests.Response) -> dict:
        try:
            payload = response.json()
        except (ValueError, TypeError) as exc:
            raise EngineError(f"storyboard motoru geçersiz JSON döndürdü: {exc}") from exc
        if not isinstance(payload, dict):
            raise EngineError("storyboard motoru JSON nesnesi döndürmedi")
        return payload

    def health(self, timeout: float | None = None) -> dict:
        """Motor sağlığını döndür; isteğe bağlı kısa probe timeout'u kullan."""
        response = self._request("get", "/v1/health", timeout=timeout, health=True)
        return self._json(response)

    def voices(self) -> dict:
        return self._json(self._request("get", "/v1/voices"))

    def render(
        self,
        storyboard: dict,
        *,
        fps: int = 24,
        width: int = 1920,
        height: int = 1080,
    ) -> str:
        response = self._request(
            "post",
            "/v1/render",
            json={
                "storyboard": storyboard,
                "fps": fps,
                "width": width,
                "height": height,
            },
        )
        payload = self._json(response)
        job_id = payload.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise EngineError("storyboard motoru geçerli bir job_id döndürmedi")
        return job_id

    def status(self, job_id: str) -> dict:
        return self._json(self._request("get", f"/v1/render/{job_id}"))

    def fetch_video(self, job_id: str, dest: Path) -> Path:
        """İndirmeyi geçici dosyada tamamla, sonra atomik olarak hedefe taşı."""
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        response = self._request(
            "get",
            f"/v1/render/{job_id}/video",
            timeout=self.video_timeout,
            stream=True,
        )
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=destination.parent,
                prefix=f".{destination.name}.",
                suffix=".tmp",
                delete=False,
            ) as output:
                temporary = Path(output.name)
                try:
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if chunk:
                            output.write(chunk)
                except requests.RequestException as exc:
                    raise EngineUnavailable(
                        f"storyboard videosu indirilemedi: {exc}"
                    ) from exc
            temporary.replace(destination)
            return destination
        finally:
            response.close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)
