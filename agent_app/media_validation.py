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

# Shared scene-asset upload rules.  The Studio scene API and the film asset
# ingest API both accept exactly these extensions and run the same deep
# content validation, so an upload cannot bypass the media guard through a
# different entry point.
SCENE_ASSET_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
SCENE_ASSET_MODEL_EXTENSIONS = {".glb", ".gltf"}
SCENE_ASSET_ALLOWED_EXTENSIONS = (
    SCENE_ASSET_IMAGE_EXTENSIONS | SCENE_ASSET_MODEL_EXTENSIONS
)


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
    try:
        from PIL import Image, UnidentifiedImageError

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
            # Structure check first.  ``verify()`` is only valid directly
            # after ``open()``; calling it on a parser-built image raises
            # "verify must be called directly after open" and would reject
            # every valid upload.
            with Image.open(upload) as im:
                fmt = (im.format or "").upper()
                im.verify()

            # Full decode; truncated/corrupt images must fail validation.
            try:
                upload.seek(0)
            except Exception:
                pass
            with Image.open(upload) as im2:
                im2.load()
                decoded_fmt = (im2.format or "").upper()
                if im2.width <= 0 or im2.height <= 0:
                    return None
            return decoded_fmt or fmt or None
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
    """Deep container probe using ffmpeg. Fail-closed when probe unavailable/fails."""
    exe = _ffmpeg_exe()
    if not exe:
        raise InvalidMediaError("Video probe unavailable: ffmpeg binary not found")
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
    except InvalidMediaError:
        raise
    except Exception as exc:
        raise InvalidMediaError(f"Video probe failed: {exc}") from exc
    finally:
        if path:
            try:
                os.remove(path)
            except Exception:
                pass


_GLTF_COMPONENT_SIZES = {
    5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4,
}
_GLTF_TYPE_COUNTS = {
    "SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16,
}


def _validate_gltf_json_obj(obj: dict, *, buffer_lengths: list[int] | None = None, allow_external_uris: bool = True) -> bool:
    if not isinstance(obj, dict):
        return False
    asset = obj.get("asset")
    if not isinstance(asset, dict):
        return False
    ver = str(asset.get("version") or "")
    if ver not in ("2.0", "2"):
        return False

    for k in ("buffers", "bufferViews", "accessors", "meshes", "nodes", "scenes", "images", "materials", "skins", "animations", "textures", "samplers"):
        if k in obj and not isinstance(obj.get(k), list):
            return False

    buffers = obj.get("buffers") if isinstance(obj.get("buffers"), list) else []
    buffer_views = obj.get("bufferViews") if isinstance(obj.get("bufferViews"), list) else []
    accessors = obj.get("accessors") if isinstance(obj.get("accessors"), list) else []

    calc_buffer_lengths: list[int | None] = []
    for i, buf in enumerate(buffers):
        if not isinstance(buf, dict):
            return False
        bl = buf.get("byteLength")
        if not isinstance(bl, int) or bl < 0:
            return False
        uri = buf.get("uri")
        if uri is not None:
            if not isinstance(uri, str):
                return False
            if uri.startswith("data:"):
                # data URI: allow, but if we have actual lengths prefer them
                pass
            elif not allow_external_uris:
                return False
        # if no uri and no actual length provided in GLB context, still accept declared byteLength
        actual = buffer_lengths[i] if buffer_lengths and i < len(buffer_lengths) else None
        if actual is not None and bl > actual:
            return False
        calc_buffer_lengths.append(actual if actual is not None else bl)

    for bv in buffer_views:
        if not isinstance(bv, dict):
            return False
        bi = bv.get("buffer")
        if not isinstance(bi, int) or bi < 0 or bi >= len(calc_buffer_lengths):
            return False
        b_off = bv.get("byteOffset", 0)
        b_len = bv.get("byteLength")
        if not isinstance(b_off, int) or b_off < 0:
            return False
        if not isinstance(b_len, int) or b_len < 0:
            return False
        stride = bv.get("byteStride")
        if stride is not None and (not isinstance(stride, int) or stride < 4 or stride > 252 or stride % 4 != 0):
            return False
        buf_len = calc_buffer_lengths[bi]
        if buf_len is not None and b_off + b_len > buf_len:
            return False

    for acc in accessors:
        if not isinstance(acc, dict):
            return False
        comp = acc.get("componentType")
        typ = acc.get("type")
        count = acc.get("count")
        if comp not in _GLTF_COMPONENT_SIZES:
            return False
        if typ not in _GLTF_TYPE_COUNTS:
            return False
        if not isinstance(count, int) or count < 0:
            return False
        bvi = acc.get("bufferView")
        if bvi is None:
            # zero-filled accessor; sparse not fully validated here
            continue
        if not isinstance(bvi, int) or bvi < 0 or bvi >= len(buffer_views):
            return False
        bv = buffer_views[bvi]
        bv_off = int(bv.get("byteOffset", 0) or 0)
        bv_len = int(bv.get("byteLength", 0) or 0)
        stride = bv.get("byteStride")
        elem_size = _GLTF_COMPONENT_SIZES[comp] * _GLTF_TYPE_COUNTS[typ]
        acc_off = int(acc.get("byteOffset", 0) or 0)
        if acc_off < 0:
            return False
        if isinstance(stride, int) and stride > 0:
            needed = acc_off + (count - 1) * stride + elem_size if count > 0 else acc_off
        else:
            needed = acc_off + count * elem_size
        if needed > bv_len:
            return False
        bi = bv.get("buffer")
        buf_len = calc_buffer_lengths[bi] if isinstance(bi, int) and 0 <= bi < len(calc_buffer_lengths) else None
        if buf_len is not None and bv_off + needed > buf_len:
            return False

    # Reject external image URIs in strict scene validation
    if not allow_external_uris:
        for img in obj.get("images") or []:
            if isinstance(img, dict):
                uri = img.get("uri")
                if isinstance(uri, str) and not uri.startswith("data:"):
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
        return "GLTF" if _validate_gltf_json_obj(obj, allow_external_uris=False) else None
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
        return False
    off = 12
    saw_json = False
    json_obj = None
    bin_chunks: list[bytes] = []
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
                json_obj = json.loads(chunk.decode("utf-8-sig"))
            except Exception:
                return False
        elif chunk_type == GLB_BIN_CHUNK:
            bin_chunks.append(chunk)
        else:
            return False
        off += chunk_len
    if off != length or not saw_json or not isinstance(json_obj, dict):
        return False
    buffer_lengths = [len(c) for c in bin_chunks]
    # GLB buffer 0 is typically the BIN chunk; if buffers declared, ensure lengths align.
    buffers = json_obj.get("buffers") if isinstance(json_obj.get("buffers"), list) else []
    if buffers and bin_chunks:
        # Most GLB files have one BIN chunk for buffer 0 with no uri.
        b0 = buffers[0] if isinstance(buffers[0], dict) else {}
        if b0.get("uri") is None and isinstance(b0.get("byteLength"), int):
            if b0["byteLength"] > len(bin_chunks[0]):
                return False
    return _validate_gltf_json_obj(json_obj, buffer_lengths=buffer_lengths or None, allow_external_uris=False)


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


def scene_asset_file_type_for_extension(ext: str) -> str:
    """Map a file extension to the ``SceneAsset.file_type`` bucket."""
    e = str(ext or "").lower()
    if e in SCENE_ASSET_MODEL_EXTENSIONS:
        return "gltf"
    if e in SCENE_ASSET_IMAGE_EXTENSIONS:
        return "image"
    return "other"


def world_asset_kind_for_extension(ext: str) -> str:
    """Map a file extension to the canonical ``WorldAsset.kind`` bucket."""
    e = str(ext or "").lower()
    if e in SCENE_ASSET_MODEL_EXTENSIONS:
        return "3d_model"
    if e in SCENE_ASSET_IMAGE_EXTENSIONS:
        return "2d_image"
    return "other"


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
            expected = IMAGE_EXTS.get(ext)
            if not fmt or (expected and fmt != expected):
                raise InvalidMediaError("File content is not a valid image")
            return fmt
        if ext in GLTF_EXTS:
            fmt = sniff_gltf_format(upload)
            if not fmt or (ext == ".glb" and fmt != "GLB") or (ext == ".gltf" and fmt != "GLTF"):
                raise InvalidMediaError("File content is not a valid glTF asset")
            return fmt
        if ext in BIN_EXTS:
            raise InvalidMediaError("Standalone .bin upload requires a glTF asset context")
        raise InvalidMediaError(f"Unsupported file type: {ext}")

    if kind == "scene_bin":
        if ext not in BIN_EXTS:
            raise InvalidMediaError(f"Unsupported file type: {ext}")
        if not sniff_bin_safe(upload):
            raise InvalidMediaError("File content is not a valid binary asset")
        return "BIN"

    raise InvalidMediaError("Unsupported media kind")
