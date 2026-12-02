"""Lightweight media content sniffing for uploads.

Avoids heavyweight dependencies. Uses PIL for images and magic bytes for
common video/container formats accepted by our endpoints.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from django.core.files.uploadedfile import UploadedFile


IMAGE_EXTS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".gif": "GIF", ".bmp": "BMP"}
GLTF_EXTS = {".glb": "GLB", ".gltf": "GLTF"}
VIDEO_EXTS = {".mp4": "MP4", ".webm": "WEBM", ".gif": "GIF", ".mov": "MOV", ".avi": "AVI", ".mkv": "MKV", ".m4v": "MP4"}
BIN_EXTS = {".bin"}


class InvalidMediaError(ValueError):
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
        try:
            if pos is not None:
                upload.seek(pos)
        except Exception:
            pass
    return head if isinstance(head, (bytes, bytearray)) else bytes(head)


def sniff_image_format(upload: UploadedFile) -> Optional[str]:
    head = _read_head(upload, 32)
    try:
        from PIL import Image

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
            with Image.open(upload) as im:
                im.verify()
            try:
                upload.seek(0)
            except Exception:
                pass
            with Image.open(upload) as im:
                fmt = (im.format or "").upper()
        finally:
            try:
                if pos is not None:
                    upload.seek(pos)
            except Exception:
                pass
        if fmt:
            return fmt
    except Exception:
        pass
    # Fallback magic bytes
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "GIF"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "WEBP"
    if head.startswith(b"BM"):
        return "BMP"
    return None


def sniff_video_format(upload: UploadedFile) -> Optional[str]:
    head = _read_head(upload, 64)
    if len(head) < 12:
        # may still be gif
        if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
            return "GIF"
        return None
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "GIF"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        # EBML: could be webm or mkv; caller may allow either
        return "WEBM_MKV"
    if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return "AVI"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        # common mp4/mov/m4v brands
        if brand in (b"qt  ",):
            return "MOV"
        return "MP4"
    return None


def sniff_gltf_format(upload: UploadedFile) -> Optional[str]:
    head = _read_head(upload, 16)
    if head.startswith(b"glTF"):
        return "GLB"
    # .gltf is JSON text; minimal check
    stripped = head.lstrip()
    if stripped.startswith(b"{"):
        return "GLTF"
    return None


def sniff_bin_safe(upload: UploadedFile) -> bool:
    """Basic .bin safety: reject obvious text/script markup payloads."""
    head = _read_head(upload, 512).lstrip().lower()
    if not head:
        return False
    # glTF buffers are binary; reject obvious web/script content accidentally uploaded as .bin
    dangerous_prefixes = (
        b"<html", b"<!doctype", b"<?php", b"<script", b"#!/", b"import ", b"def ", b"function ",
    )
    if any(head.startswith(p) for p in dangerous_prefixes):
        return False
    if b"<script" in head or b"javascript:" in head:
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
        if not fmt or (expected and fmt != expected and not (expected == "JPEG" and fmt == "JPEG")):
            # allow jpg/jpeg alias already normalized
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
