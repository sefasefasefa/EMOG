"""Rust storyboard motorunun şema sözleşmesini doğrula."""

import re
from typing import Any


STORYBOARD_VERSION = 1

SILHOUETTES = ("adult", "child", "elder")
SCENE_TIMES = ("day", "dawn", "dusk", "night", "interior")
SCENE_SHOTS = ("establishing", "wide", "medium", "close", "over_shoulder")
BACKGROUND_KINDS = (
    "street",
    "shop",
    "interior",
    "abstract",
    "landscape",
    "city",
    "nature",
)
CAMERA_MOVES = ("static", "pan_left", "pan_right", "zoom_in", "zoom_out")
BEAT_KINDS = ("action", "dialogue", "narration", "title")

ROOT_FIELDS = (
    "version",
    "title",
    "logline",
    "language",
    "style",
    "characters",
    "scenes",
    "audio",
)
CHARACTER_FIELDS = ("id", "name", "silhouette", "palette")
SCENE_FIELDS = (
    "id",
    "location",
    "time",
    "mood",
    "shot",
    "duration",
    "background",
    "camera",
    "beats",
)
BACKGROUND_FIELDS = ("kind", "palette")
CAMERA_FIELDS = ("move", "intensity")
BEAT_FIELDS = ("kind", "speaker", "text", "duration")
BEAT_REQUIRED_FIELDS = ("kind", "text", "duration")
AUDIO_FIELDS = ("tts", "voice", "rate", "music")
AUDIO_REQUIRED_FIELDS = ("tts", "rate", "music")

_PALETTE_PATTERN = re.compile(r"#[0-9a-fA-F]{6}")


class StoryboardError(ValueError):
    """Storyboard hatasını kullanıcıya gösterilebilir JSON yoluyla taşı."""

    def __init__(self, message: str, path: str = ""):
        self.path = path
        self.message = f"{path}: {message}" if path else message
        super().__init__(self.message)


def _field_path(parent: str, field: str) -> str:
    return f"{parent}.{field}" if parent else field


def _require_object(value: Any, path: str, allowed_fields: tuple[str, ...]) -> dict:
    if not isinstance(value, dict):
        raise StoryboardError("must be an object", path)
    allowed = set(allowed_fields)
    for field in value:
        if field not in allowed:
            field_path = _field_path(path, str(field))
            raise StoryboardError(f"unknown field: {field}", field_path)
    return value


def _require_fields(value: dict, required_fields: tuple[str, ...], path: str) -> None:
    for field in required_fields:
        if field not in value:
            raise StoryboardError("missing field", _field_path(path, field))


def _require_list(value: Any, path: str) -> list:
    if not isinstance(value, list):
        raise StoryboardError("must be an array", path)
    return value


def _require_string(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise StoryboardError("must be a string", path)
    return value


def _require_nullable_string(value: Any, path: str) -> None:
    if value is not None and not isinstance(value, str):
        raise StoryboardError("must be a string or null", path)


def _require_integer(value: Any, path: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoryboardError("must be an integer", path)


def _require_number(value: Any, path: str) -> None:
    # Python'da bool int alt sınıfıdır; JSON sayısı olarak kabul edilemez.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StoryboardError("must be a number", path)


def _require_boolean(value: Any, path: str) -> None:
    if not isinstance(value, bool):
        raise StoryboardError("must be a boolean", path)


def _require_non_empty(value: str, path: str) -> None:
    if not value.strip():
        raise StoryboardError("must not be empty", path)


def _require_allowed(value: str, allowed: tuple[str, ...], path: str) -> None:
    if value not in allowed:
        raise StoryboardError(f"must be one of: {', '.join(allowed)}", path)


def _require_range(value: int | float, minimum: float, maximum: float, path: str) -> None:
    if not minimum <= value <= maximum:
        raise StoryboardError(f"must be between {minimum} and {maximum}", path)


def _require_palette(value: str, path: str) -> None:
    if _PALETTE_PATTERN.fullmatch(value) is None:
        raise StoryboardError("must use #rrggbb format", path)


def _validate_character_structure(character: Any, path: str) -> None:
    _require_object(character, path, CHARACTER_FIELDS)
    for field in CHARACTER_FIELDS:
        if field in character:
            _require_string(character[field], _field_path(path, field))
    _require_fields(character, CHARACTER_FIELDS, path)


def _validate_background_structure(background: Any, path: str) -> None:
    _require_object(background, path, BACKGROUND_FIELDS)
    if "kind" in background:
        _require_string(background["kind"], _field_path(path, "kind"))
    if "palette" in background:
        palette_path = _field_path(path, "palette")
        palette = _require_list(background["palette"], palette_path)
        for index, color in enumerate(palette):
            _require_string(color, f"{palette_path}[{index}]")
    _require_fields(background, BACKGROUND_FIELDS, path)


def _validate_camera_structure(camera: Any, path: str) -> None:
    _require_object(camera, path, CAMERA_FIELDS)
    if "move" in camera:
        _require_string(camera["move"], _field_path(path, "move"))
    if "intensity" in camera:
        _require_number(camera["intensity"], _field_path(path, "intensity"))
    _require_fields(camera, CAMERA_FIELDS, path)


def _validate_beat_structure(beat: Any, path: str) -> None:
    _require_object(beat, path, BEAT_FIELDS)
    for field in ("kind", "text"):
        if field in beat:
            _require_string(beat[field], _field_path(path, field))
    if "speaker" in beat:
        _require_nullable_string(beat["speaker"], _field_path(path, "speaker"))
    if "duration" in beat:
        _require_number(beat["duration"], _field_path(path, "duration"))
    _require_fields(beat, BEAT_REQUIRED_FIELDS, path)


def _validate_scene_structure(scene: Any, path: str) -> None:
    _require_object(scene, path, SCENE_FIELDS)
    for field in ("id", "location", "time", "mood", "shot"):
        if field in scene:
            _require_string(scene[field], _field_path(path, field))
    if "duration" in scene:
        _require_number(scene["duration"], _field_path(path, "duration"))
    if "background" in scene:
        _validate_background_structure(
            scene["background"], _field_path(path, "background")
        )
    if "camera" in scene:
        _validate_camera_structure(scene["camera"], _field_path(path, "camera"))
    if "beats" in scene:
        beats_path = _field_path(path, "beats")
        beats = _require_list(scene["beats"], beats_path)
        for index, beat in enumerate(beats):
            _validate_beat_structure(beat, f"{beats_path}[{index}]")
    _require_fields(scene, SCENE_FIELDS, path)


def _validate_audio_structure(audio: Any, path: str) -> None:
    _require_object(audio, path, AUDIO_FIELDS)
    for field in ("tts", "music"):
        if field in audio:
            _require_boolean(audio[field], _field_path(path, field))
    if "voice" in audio:
        _require_nullable_string(audio["voice"], _field_path(path, "voice"))
    if "rate" in audio:
        _require_number(audio["rate"], _field_path(path, "rate"))
    _require_fields(audio, AUDIO_REQUIRED_FIELDS, path)


def _validate_structure(data: Any) -> dict:
    _require_object(data, "", ROOT_FIELDS)
    if "version" in data:
        _require_integer(data["version"], "version")
    for field in ("title", "logline", "language", "style"):
        if field in data:
            _require_string(data[field], field)
    if "characters" in data:
        characters = _require_list(data["characters"], "characters")
        for index, character in enumerate(characters):
            _validate_character_structure(character, f"characters[{index}]")
    if "scenes" in data:
        scenes = _require_list(data["scenes"], "scenes")
        for index, scene in enumerate(scenes):
            _validate_scene_structure(scene, f"scenes[{index}]")
    if "audio" in data:
        _validate_audio_structure(data["audio"], "audio")
    # Serde gibi önce mevcut alanların tiplerini, sonra eksik alanları bildir.
    _require_fields(data, ROOT_FIELDS, "")
    return data


def _validate_values(data: dict) -> None:
    if data["version"] != STORYBOARD_VERSION:
        raise StoryboardError("unsupported version", "version")
    for field in ("title", "logline", "language", "style"):
        _require_non_empty(data[field], field)
    if not data["scenes"]:
        raise StoryboardError("must contain at least one scene", "scenes")

    for index, character in enumerate(data["characters"]):
        path = f"characters[{index}]"
        _require_non_empty(character["id"], f"{path}.id")
        _require_non_empty(character["name"], f"{path}.name")
        _require_allowed(character["silhouette"], SILHOUETTES, f"{path}.silhouette")
        _require_palette(character["palette"], f"{path}.palette")

    for scene_index, scene in enumerate(data["scenes"]):
        scene_path = f"scenes[{scene_index}]"
        _require_non_empty(scene["id"], f"{scene_path}.id")
        _require_non_empty(scene["location"], f"{scene_path}.location")
        _require_allowed(scene["time"], SCENE_TIMES, f"{scene_path}.time")
        _require_non_empty(scene["mood"], f"{scene_path}.mood")
        _require_non_empty(scene["shot"], f"{scene_path}.shot")
        _require_allowed(scene["shot"], SCENE_SHOTS, f"{scene_path}.shot")
        _require_range(scene["duration"], 1.0, 30.0, f"{scene_path}.duration")

        background = scene["background"]
        background_path = f"{scene_path}.background"
        _require_allowed(
            background["kind"], BACKGROUND_KINDS, f"{background_path}.kind"
        )
        palette = background["palette"]
        palette_path = f"{background_path}.palette"
        if not palette:
            raise StoryboardError("must contain at least one color", palette_path)
        for palette_index, color in enumerate(palette):
            _require_palette(color, f"{palette_path}[{palette_index}]")

        camera = scene["camera"]
        camera_path = f"{scene_path}.camera"
        _require_allowed(camera["move"], CAMERA_MOVES, f"{camera_path}.move")
        _require_range(camera["intensity"], 0.0, 1.0, f"{camera_path}.intensity")

        for beat_index, beat in enumerate(scene["beats"]):
            beat_path = f"{scene_path}.beats[{beat_index}]"
            _require_allowed(beat["kind"], BEAT_KINDS, f"{beat_path}.kind")
            _require_non_empty(beat["text"], f"{beat_path}.text")
            _require_range(beat["duration"], 0.2, 30.0, f"{beat_path}.duration")

    _require_range(data["audio"]["rate"], 0.5, 2.0, "audio.rate")


def validate_storyboard(data: Any) -> dict:
    """Geçerli storyboard'u değiştirmeden döndür, aksi halde hata yükselt."""
    storyboard = _validate_structure(data)
    _validate_values(storyboard)
    return storyboard
