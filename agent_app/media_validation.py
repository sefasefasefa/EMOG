"""Deep-ish media/content validation for uploads.

Uses lightweight stdlib + PIL checks, structural GLB/GLTF validation, basic
binary sanity checks, and optional ffmpeg probe (via imageio-ffmpeg) for video.
No heavy new dependencies.
"""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from django.core.files.uploadedfile import UploadedFile


IMAGE_EXTS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".gif": "GIF", ".bmp": "BMP"}
GLTF_EXTS = {".glb": "GLB", ".gltf": "GLTF"}
VIDEO_EXTS = {".mp4": "MP4", ".webm": "WEBM", ".gif": "GIF", ".mov": "MOV", ".avi": "AVI", ".mkv": "MKV", ".m4v": "MP4"}
BIN_EXTS = {".bin"}
GLB_JSON_CHUNK = 0x4E4F534A
GLB_BIN_CHUNK = 0x004E4942
MEDIA_PROBE_TIMEOUT = 8


class InvalidMediaError(ValueError):
    pass


def _restore_pos(upload: UploadedFile, pos):
    try:
        if pos is not None:
            upload.seek(pos)
    except Exception:
        pass


def _read_head(upload: UploadedFile, n: int = 64) -> bytes:
    pos = None
    try:
        pos = upload.tell()
    except Exception:
        pos = None
    try:
        try:
            upload.seek(0)
        except Exception:
            pass
        head = upload.read(n) or b""
    finally:
        _restore_pos(upload, pos)
    return head if isinstance(head, (bytes, bytearray)) else bytes(head)


def _read_all(upload: UploadedFile, limit: int = 8 * 1024 * 1024) -> bytes:
    pos = None
    try:
        pos = upload.tell()
    except Exception:
        pos = None
    try:
        try:
            upload.seek(0)
        except Exception:
            pass
        data = upload.read(limit + 1) or b""
    finally:
        _restore_pos(upload, pos)
    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        data = bytes(data)
    if len(data) > limit:
        raise InvalidMediaError("File too large for deep validation")
    return data


def _materialize_upload(upload: UploadedFile, suffix: str) -> str:
    """Write upload to a temp file for external probes; caller removes it."""
    pos = None
    try:
        pos = upload.tell()
    except Exception:
        pos = None
    fd, path = tempfile.mkstemp(suffix=suffix)
    try:
        try:
            upload.seek(0)
        except Exception:
            pass
        with os.fdopen(fd, "wb") as fh:
            for chunk in upload.chunks():
                if chunk:
                    fh.write(chunk)
        return path
    finally:
        _restore_pos(upload, pos)


def sniff_image_format(upload: UploadedFile) -> Optional[str]:
    head = _read_head(upload, 32)
    try:
        from PIL import Image, ImageFile, UnidentifiedImageError

        pos = None
        try:
            pos = upload.tell()
        except Exception:
            pos = None
        try:
            try:
                upload.seek(0)
            except Exception:
                pass
            # Full parse+decode; truncated/corrupt images must fail validation.
            p = ImageFile.Parser()
            while True:
                chunk = upload.read(64 * 1024)
                if not chunk:
                    break
                p.feed(chunk)
            im = p.close()
            im.verify()

            try:
                upload.seek(0)
            except Exception:
                pass
            with Image.open(upload) as im2:
                im2.load()
                fmt = (im2.format or "").upper()
                if im2.width <= 0 or im2.height <= 0:
                    return None
            return fmt or None
        finally:
            _restore_pos(upload, pos)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        return None
    except Exception:
        return None


def sniff_video_format(upload: UploadedFile) -> Optional[str]:
    head = _read_head(upload, 64)
    if len(head) < 12:
        if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
            return "GIF"
        return None
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "GIF"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "WEBM_MKV"
    if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return "AVI"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"qt  ",):
            return "MOV"
        return "MP4"
    return None


def _ffmpeg_exe() -> Optional[str]:
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        return exe if exe and os.path.exists(exe) else None
    except Exception:
        return None


def probe_video_with_ffmpeg(upload: UploadedFile) -> bool:
    """Deep container probe using ffmpeg. Returns True if decodable enough."""
    exe = _ffmpeg_exe()
    if not exe:
        return True  # best-effort fallback: magic sniff already passed
    suffix = Path(getattr(upload, "name", "") or ".bin").suffix.lower() or ".bin"
    path = None
    try:
        path = _materialize_upload(upload, suffix=suffix)
        proc = subprocess.run(
            [exe, "-v", "error", "-i", path, "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=MEDIA_PROBE_TIMEOUT,
            check=False,
        )
        err = (proc.stderr or "") + "\n" + (proc.stdout or "")
        low = err.lower()
        # ffmpeg may exit 0 with warnings; reject clear structural failures
        bad_markers = (
            "invalid data found",
            "moov atom not found",
            "ebml header parsing failed",
            "error opening input",
            "invalid as first byte of an ebml number",
            "could not find codec parameters",
            "misdetection possible",
        )
        if proc.returncode != 0:
            return False
        if any(m in low for m in bad_markers):
            return False
        return True
    except Exception:
        return False
    finally:
        if path:
            try:
                os.remove(path)
            except Exception:
                pass


def _validate_gltf_json_obj(obj: dict) -> bool:
    if not isinstance(obj, dict):
        return False
    asset = obj.get("asset")
    if not isinstance(asset, dict):
        return False
    ver = str(asset.get("version") or "")
    if ver not in ("2.0", "2"):
        return False
    # structural sanity for common arrays
    for k in ("buffers", "bufferViews", "accessors", "meshes", "nodes", "scenes", "images", "materials"):
        if k in obj and not isinstance(obj.get(k), list):
            return False
    # bufferView references
    if isinstance(obj.get("bufferViews"), list):
        buffers = obj.get("buffers") if isinstance(obj.get("buffers"), list) else []
        for bv in obj["bufferViews"]:
            if not isinstance(bv, dict):
                return False
            bi = bv.get("buffer")
            if bi is not None and (not isinstance(bi, int) or bi < 0 or bi >= len(buffers)):
                return False
    return True


def sniff_gltf_format(upload: UploadedFile) -> Optional[str]:
    head = _read_head(upload, 20)
    if head.startswith(b"glTF"):
        data = _read_all(upload, limit=8 * 1024 * 1024)
        if not _validate_glb_bytes(data):
            return None
        return "GLB"
    # .gltf is JSON text
    data = _read_head(upload, 4096).lstrip()
    if not data.startswith(b"{"):
        return None
    try:
        full = _read_all(upload, limit=2 * 1024 * 1024)
        obj = json.loads(full.decode("utf-8-sig"))
        return "GLTF" if _validate_gltf_json_obj(obj) else None
    except Exception:
        return None


def _validate_glb_bytes(data: bytes) -> bool:
    if len(data) < 20 or data[:4] != b"glTF":
        return False
    try:
        version, length = struct.unpack_from("<II", data, 4)
    except Exception:
        return False
    if version != 2 or length < 20 or length > len(data):
        # allow file larger than declared? no
        return False
    off = 12
    saw_json = False
    while off + 8 <= length:
        try:
            chunk_len, chunk_type = struct.unpack_from("<II", data, off)
        except Exception:
            return False
        off += 8
        if chunk_len < 0 or off + chunk_len > length:
            return False
        chunk = data[off : off + chunk_len]
        if chunk_type == GLB_JSON_CHUNK:
            saw_json = True
            try:
                obj = json.loads(chunk.decode("utf-8-sig"))
            except Exception:
                return False
            if not _validate_gltf_json_obj(obj):
                return False
        elif chunk_type == GLB_BIN_CHUNK:
            # binary chunk is opaque but must be present as bytes
            if not isinstance(chunk, (bytes, bytearray)):
                return False
        else:
            # unknown chunk type is not expected in GLB 2.0 strict validation
            return False
        off += chunk_len
    if off != length:
        return False
    return saw_json


def sniff_bin_safe(upload: UploadedFile) -> bool:
    """Basic binary safety for .bin scene buffers."""
    data = _read_all(upload, limit=2 * 1024 * 1024)
    if not data:
        return False
    head = data[:512].lstrip().lower()
    dangerous_prefixes = (
        b"<html", b"<!doctype", b"<?php", b"<script", b"#!/", b"import ", b"def ", b"function ",
        b"mzh", b"pk\x03\x04",  # exe/zip masquerade
    )
    if any(head.startswith(p) for p in dangerous_prefixes):
        return False
    low = data.lower()
    if b"<script" in low or b"javascript:" in low or b"<?php" in low:
        return False
    # Heuristic: reject mostly-text payloads pretending to be binary buffers
    sample = data[:4096]
    if sample:
        textish = sum(1 for b in sample if 9 <= b <= 13 or 32 <= b <= 126)
        ratio = textish / len(sample)
        if ratio > 0.95 and b"\x00" not in sample[:256]:
            return False
    return True


def validate_uploaded_media(upload: UploadedFile, *, allowed_exts: set[str], kind: str) -> str:
    name = getattr(upload, "name", "") or "upload"
    ext = Path(name).suffix.lower()
    if ext not in allowed_exts:
        raise InvalidMediaError(f"Unsupported file type: {ext or '(none)'}")

    if kind == "image":
        fmt = sniff_image_format(upload)
        expected = IMAGE_EXTS.get(ext)
        if not fmt or (expected and fmt != expected):
            raise InvalidMediaError("File content is not a valid image")
        return fmt

    if kind == "video":
        fmt = sniff_video_format(upload)
        if not fmt:
            raise InvalidMediaError("File content is not a valid supported video")
        if ext in {".mp4", ".m4v"} and fmt != "MP4":
            raise InvalidMediaError("File content does not match mp4")
        if ext == ".mov" and fmt not in ("MOV", "MP4"):
            raise InvalidMediaError("File content does not match mov")
        if ext == ".webm" and fmt != "WEBM_MKV":
            raise InvalidMediaError("File content does not match webm")
        if ext == ".mkv" and fmt != "WEBM_MKV":
            raise InvalidMediaError("File content does not match mkv")
        if ext == ".avi" and fmt != "AVI":
            raise InvalidMediaError("File content does not match avi")
        if ext == ".gif" and fmt != "GIF":
            raise InvalidMediaError("File content does not match gif")
        if ext != ".gif" and not probe_video_with_ffmpeg(upload):
            raise InvalidMediaError("File content failed video probe")
        return fmt

    if kind == "scene":
        if ext in IMAGE_EXTS:
            fmt = sniff_image_format(upload)
            if not fmt:
                raise InvalidMediaError("File content is not a valid image")
            return fmt
        if ext in GLTF_EXTS:
            fmt = sniff_gltf_format(upload)
            if not fmt or (ext == ".glb" and fmt != "GLB") or (ext == ".gltf" and fmt != "GLTF"):
                raise InvalidMediaError("File content is not a valid glTF asset")
            return fmt
        if ext in BIN_EXTS:
            if not sniff_bin_safe(upload):
                raise InvalidMediaError("File content is not a valid binary asset")
            return "BIN"
        raise InvalidMediaError(f"Unsupported file type: {ext}")

    raise InvalidMediaError("Unsupported media kind")
