"""Kullanıcı senaryosu, LLM ve deterministik fallback ile storyboard planla."""

import hashlib
import json
import math
import re

from django.conf import settings

from agent_app.storyboard.prompts import SYSTEM_PROMPT, build_user_prompt
from agent_app.storyboard.schema import validate_storyboard


_BACKGROUND_PALETTES = {
    "shop": ["#f2c14e", "#3d405b"],
    "street": ["#1b263b", "#e0e1dd"],
    "interior": ["#8d6e63", "#fff3e0"],
    "city": ["#415a77", "#e0e1dd"],
    "nature": ["#2d6a4f", "#d8f3dc"],
    "abstract": ["#3d405b", "#f2c14e"],
    "landscape": ["#52796f", "#cad2c5"],
}
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")

# Shot türüne göre kamera hareketi — "static" her sahneye tek kare görünüm verir.
_CAMERA_BY_SHOT = {
    "establishing": ("zoom_in", 0.3),
    "wide": ("pan_right", 0.4),
    "medium": ("pan_left", 0.3),
    "close": ("zoom_in", 0.2),
    "over_shoulder": ("pan_right", 0.25),
}
_DIALOGUE = re.compile(r"^([^:\n]{1,60}):\s+(.+)$", re.DOTALL)
# Uzun tek cümleleri kelime sınırında bölerek sahne/beat çeşitliliği üret.
_CHUNK_MAX_LEN = 90
_SILHOUETTE_HINTS = (
    ("child", ("çocuk", "cocuk", "child", "küçük", "kucuk")),
    ("elder", ("yaşlı", "yasli", "dede", "nine", "ihtiyar", "elder")),
)


def _llm_create_resilient(**kwargs):
    """Ağır views modülünü ve LLM bağımlılığını yalnızca çağrı anında yükle."""
    from agent_app.views import llm_create_resilient

    return llm_create_resilient(**kwargs)


def _search(query: str, count: int = 5):
    """Arama bağımlılığını çağrı anında yükle; varsayılan akış import etmez."""
    from agent_app.buildkit.search import search

    return search(query, count=count)


def _safe_duration(duration) -> float:
    try:
        value = float(duration)
    except (TypeError, ValueError):
        return 10.0
    if not math.isfinite(value) or value <= 0:
        return 10.0
    return value


def _clean_text(value, default: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text or default


def _split_script(script: str) -> list[str]:
    """Boş satırları, satırları ve cümleleri sıralarını bozmadan ayır."""
    segments = []
    normalized = str(script or "").replace("\r\n", "\n").replace("\r", "\n")
    for paragraph in re.split(r"\n\s*\n+", normalized):
        for line in paragraph.splitlines():
            line = line.strip()
            if not line:
                continue
            segments.extend(part.strip() for part in _SENTENCE_SPLIT.split(line) if part.strip())
    return segments


def _beat_specs(segments: list[str], *, dialogue: bool) -> list[dict]:
    specs = []
    for segment in segments:
        match = _DIALOGUE.match(segment) if dialogue else None
        if match:
            speaker, text = match.group(1).strip(), match.group(2).strip()
            if speaker and text:
                specs.append({"kind": "dialogue", "speaker": speaker, "text": text})
                continue
        specs.append({"kind": "narration", "speaker": None, "text": segment})
    return specs


def _chunk_segments(segments: list[str], max_len: int = _CHUNK_MAX_LEN) -> list[str]:
    """Uzun segmentleri kelime sınırında böl; kısa segmentleri olduğu gibi bırak."""
    chunks: list[str] = []
    for segment in segments:
        if len(segment) <= max_len:
            chunks.append(segment)
            continue
        current = ""
        for word in segment.split(" "):
            if current and len(current) + 1 + len(word) > max_len:
                chunks.append(current)
                current = word
            else:
                current = f"{current} {word}".strip()
        if current:
            chunks.append(current)
    return chunks


def _silhouette_for(speaker: str) -> str:
    text = str(speaker).casefold()
    for silhouette, hints in _SILHOUETTE_HINTS:
        if any(hint in text for hint in hints):
            return silhouette
    return "adult"


def _palette_for(name: str) -> str:
    digest = hashlib.md5(str(name).strip().casefold().encode("utf-8")).hexdigest()
    return f"#{digest[:6]}"


def _normalize_speakers(storyboard: dict) -> dict:
    """Konuşmacı olarak karakter id'si ("c1") verildiyse ada çevir.

    Motor (characters.rs) beat.speaker ile character.name'i eşleştirir ve
    altyazıya konuşmacı adını yazar; bu yüzden speaker her zaman name olmalı.
    """
    id_to_name = {
        str(character.get("id")): character.get("name")
        for character in storyboard.get("characters", [])
        if isinstance(character, dict)
    }
    for scene in storyboard.get("scenes", []):
        for beat in scene.get("beats", []):
            if not isinstance(beat, dict):
                continue
            speaker = beat.get("speaker")
            if speaker and str(speaker) in id_to_name:
                beat["speaker"] = id_to_name[str(speaker)]
    return storyboard


def _characters_from_specs(specs: list[dict]) -> list[dict]:
    """Diyalog konuşmacılarından, ilk görülen sırayla karakter listesi üret."""
    characters: list[dict] = []
    seen: set[str] = set()
    for spec in specs:
        if spec.get("kind") != "dialogue":
            continue
        speaker = spec.get("speaker")
        if not speaker or speaker in seen:
            continue
        seen.add(speaker)
        characters.append(
            {
                "id": f"c{len(characters) + 1}",
                "name": speaker,
                "silhouette": _silhouette_for(speaker),
                "palette": _palette_for(speaker),
            }
        )
    return characters


def _partition(specs: list[dict], count: int) -> list[list[dict]]:
    return [
        specs[index * len(specs) // count : (index + 1) * len(specs) // count]
        for index in range(count)
    ]


def _allocate_duration(
    weights: list[int], total: float, minimums: list[float], maximums: list[float]
) -> list[float]:
    """Süreyi ağırlıklı dağıt; şema sınırları içindeki en yakın toplamı kullan."""
    target = min(max(total, sum(minimums)), sum(maximums))
    values = list(minimums)
    remaining = target - sum(values)
    while remaining > 1e-9:
        active = [i for i, value in enumerate(values) if value < maximums[i] - 1e-9]
        if not active:
            break
        weight_total = sum(max(1, weights[i]) for i in active)
        consumed = 0.0
        for i in active:
            share = remaining * max(1, weights[i]) / weight_total
            addition = min(share, maximums[i] - values[i])
            values[i] += addition
            consumed += addition
        if consumed <= 1e-9:
            break
        remaining -= consumed
    return values


def _camera_for_shot(shot: str, scene_index: int) -> dict:
    """Shot türüne göre kamera; pan yönü sahne indeksine göre dönüşümlü değişir."""
    move, intensity = _CAMERA_BY_SHOT.get(shot, ("zoom_in", 0.25))
    if move in ("pan_left", "pan_right") and scene_index % 2 == 1:
        move = "pan_right" if move == "pan_left" else "pan_left"
    return {"move": move, "intensity": intensity}


def _build_storyboard(
    *,
    title: str,
    logline: str,
    language: str,
    style: str,
    duration: float,
    specs: list[dict],
    location: str,
    time_of_day: str,
    background_kind: str,
) -> dict:
    scene_count = min(3, len(specs))
    scene_count = max(1, scene_count, math.ceil(duration / 30.0))
    scene_count = min(scene_count, len(specs))
    groups = _partition(specs, scene_count)
    scene_minimums = [max(1.0, 0.2 * len(group)) for group in groups]
    scene_durations = _allocate_duration(
        [sum(max(1, len(beat["text"])) for beat in group) for group in groups],
        duration,
        scene_minimums,
        [30.0] * scene_count,
    )

    scenes = []
    for index, (group, scene_duration) in enumerate(zip(groups, scene_durations)):
        beat_durations = _allocate_duration(
            [max(1, len(beat["text"])) for beat in group],
            scene_duration,
            [0.2] * len(group),
            [30.0] * len(group),
        )
        rounded_durations = [round(value, 3) for value in beat_durations]
        # Bağımsız yuvarlama sahne sınırını aşmasın; kalanı son beat'e uygula.
        rounded_durations[-1] = round(
            rounded_durations[-1] + scene_duration - sum(rounded_durations), 3
        )
        beats = [
            {
                "kind": beat["kind"],
                "speaker": beat["speaker"],
                "text": beat["text"],
                "duration": beat_duration,
            }
            for beat, beat_duration in zip(group, rounded_durations)
        ]
        scenes.append(
            {
                "id": f"s{index + 1}",
                "location": location,
                "time": time_of_day,
                "mood": "sinematik",
                "shot": ("establishing", "wide", "medium")[index % 3],
                "duration": round(sum(beat["duration"] for beat in beats), 3),
                "background": {
                    "kind": background_kind,
                    "palette": list(_BACKGROUND_PALETTES[background_kind]),
                },
                "camera": _camera_for_shot(
                    ("establishing", "wide", "medium")[index % 3], index
                ),
                "beats": beats,
            }
        )

    storyboard = {
        "version": 1,
        "title": title,
        "logline": logline,
        "language": language,
        "style": style,
        "characters": _characters_from_specs(specs),
        "scenes": scenes,
        "audio": {"tts": True, "voice": None, "rate": 1.0, "music": False},
    }
    return validate_storyboard(storyboard)


def structure_user_script(
    script: str, *, duration: int, style: str, language: str
) -> dict:
    """Kullanıcı metnini LLM olmadan diyalog ve anlatım beat'lerine böl."""
    segments = _chunk_segments(_split_script(script))
    if not segments:
        raise ValueError("kullanıcı senaryosu boş")
    specs = _beat_specs(segments, dialogue=True)
    return _build_storyboard(
        title=_clean_text(segments[0], "Kullanıcı Senaryosu")[:80],
        logline=_clean_text(script, "Kullanıcı senaryosu")[:240],
        language=_clean_text(language, "tr"),
        style=_clean_text(style, "cinematic-2d"),
        duration=_safe_duration(duration),
        specs=specs,
        location="Kullanıcı senaryosu",
        time_of_day="day",
        background_kind="abstract",
    )


def _fallback_time(prompt: str) -> str:
    for keyword, value in (
        ("gece", "night"),
        ("sabah", "dawn"),
        ("akşam", "dusk"),
        ("gündüz", "day"),
    ):
        if keyword in prompt:
            return value
    return "day"


def _fallback_background(prompt: str) -> tuple[str, str]:
    for keywords, kind, location in (
        (("bakkal", "shop"), "shop", "Bakkal"),
        (("sokak",), "street", "Sokak"),
        (("şehir",), "city", "Şehir"),
        (("orman", "doğa"), "nature", "Doğa"),
    ):
        if any(keyword in prompt for keyword in keywords):
            return kind, location
    return "abstract", "Soyut sahne"


def fallback_storyboard(
    prompt: str, *, duration: int, style: str, language: str
) -> dict:
    """Anahtar kelimelerden aynı girdiye her zaman aynı geçerli planı üret."""
    normalized = _clean_text(prompt, "Sessiz sahne")
    segments = _chunk_segments(_split_script(normalized) or [normalized])
    background_kind, location = _fallback_background(normalized.casefold())
    return _build_storyboard(
        title=normalized[:80],
        logline=normalized[:240],
        language=_clean_text(language, "tr"),
        style=_clean_text(style, "cinematic-2d"),
        duration=_safe_duration(duration),
        specs=_beat_specs(segments, dialogue=True),
        location=location,
        time_of_day=_fallback_time(normalized.casefold()),
        background_kind=background_kind,
    )


def _extract_json(content: str) -> dict:
    """Kod bloğunu ve çevre açıklamayı ayıklayıp ilk JSON nesnesini oku."""
    text = str(content or "").strip()
    text = re.sub(r"```(?:json)?\s*|\s*```", "", text, flags=re.IGNORECASE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("LLM yanıtında JSON nesnesi yok")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("storyboard bir JSON nesnesi olmalı")
    return value


def _research(prompt: str) -> list[dict]:
    try:
        response = _search(prompt, count=5)
        results = getattr(response, "results", []) or []
        return [
            {
                "title": str(item.get("title") or item.get("url") or ""),
                "url": str(item.get("url") or ""),
                "snippet": str(item.get("snippet") or ""),
            }
            for item in results
            if isinstance(item, dict) and item.get("url")
        ]
    except Exception:
        return []


def _research_meta(research: list[dict]) -> list[dict]:
    return [{"title": item["title"], "url": item["url"]} for item in research]


def _model_id():
    try:
        return (getattr(settings, "NVIDIA_TASK_MODELS", {}) or {}).get("default")
    except Exception:
        return None


def _storyboard_duration(storyboard: dict) -> float:
    return round(sum(float(scene["duration"]) for scene in storyboard["scenes"]), 3)


def _with_duration_meta(
    storyboard: dict, meta: dict, requested_duration: float
) -> dict:
    requested = _safe_duration(requested_duration)
    actual = _storyboard_duration(storyboard)
    shortfall = actual < requested
    meta.update(
        {
            "requested_duration": requested,
            "actual_duration": actual,
            "duration_shortfall": shortfall,
        }
    )
    if shortfall:
        meta["notes"] = (
            f"{meta['notes']} İstenen süre {requested:g} saniye, storyboard süresi "
            f"{actual:g} saniye; storyboard istenenden daha kısa."
        )
    return meta


def plan_storyboard(
    *,
    prompt: str,
    duration: int,
    user_script: str | None = None,
    research: bool = False,
    style: str = "cinematic-2d",
    language: str = "tr",
) -> tuple[dict, dict]:
    """Her durumda geçerli storyboard ve dürüst üretim metadatası döndür."""
    requested_duration = _safe_duration(duration)
    # Boş/boşluklu senaryo alanı "verilmedi" sayılır; istek LLM'e gider.
    if user_script is not None and not str(user_script).strip():
        user_script = None
    if user_script is not None:
        try:
            try:
                data = json.loads(user_script)
            except (TypeError, json.JSONDecodeError):
                storyboard = structure_user_script(
                    user_script,
                    duration=requested_duration,
                    style=style,
                    language=language,
                )
            else:
                storyboard = _normalize_speakers(validate_storyboard(data))
            return storyboard, _with_duration_meta(
                storyboard,
                {
                    "source": "user_script",
                    "model": None,
                    "research": [],
                    "notes": "Kullanıcı senaryosu doğrudan kullanıldı.",
                },
                requested_duration,
            )
        except Exception:
            storyboard = fallback_storyboard(
                prompt, duration=requested_duration, style=style, language=language
            )
            return storyboard, _with_duration_meta(
                storyboard,
                {
                    "source": "llm_fallback",
                    "model": None,
                    "research": [],
                    "notes": "Kullanıcı senaryosu yapılandırılamadı; deterministik senaryo üretildi.",
                },
                requested_duration,
            )

    research_items = _research(prompt) if research else []
    research_meta = _research_meta(research_items)
    model = _model_id()
    if not model:
        storyboard = fallback_storyboard(
            prompt, duration=requested_duration, style=style, language=language
        )
        return storyboard, _with_duration_meta(
            storyboard,
            {
                "source": "llm_fallback",
                "model": None,
                "research": research_meta,
                "notes": "LLM modeli yapılandırılmadı; deterministik senaryo üretildi.",
            },
            requested_duration,
        )

    try:
        response = _llm_create_resilient(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": build_user_prompt(
                        prompt,
                        duration=requested_duration,
                        style=style,
                        language=language,
                        research=research_items,
                    ),
                },
            ],
            temperature=0.2,
            max_tokens=4096,
        )
        content = response.choices[0].message.content
        storyboard = _normalize_speakers(validate_storyboard(_extract_json(content)))
        actual_duration = _storyboard_duration(storyboard)
        if (
            actual_duration < 0.5 * requested_duration
            or actual_duration > 2.0 * requested_duration
        ):
            raise ValueError("LLM storyboard süresi istenen süreden çok sapıyor")
        return storyboard, _with_duration_meta(
            storyboard,
            {
                "source": "llm",
                "model": model,
                "research": research_meta,
                "notes": "LLM storyboard çıktısı kapalı şemayla doğrulandı.",
            },
            requested_duration,
        )
    except Exception:
        storyboard = fallback_storyboard(
            prompt, duration=requested_duration, style=style, language=language
        )
        return storyboard, _with_duration_meta(
            storyboard,
            {
                "source": "llm_fallback",
                "model": model,
                "research": research_meta,
                "notes": "LLM çıktısı geçersizdi veya çağrı başarısızdı; deterministik senaryo üretildi.",
            },
            requested_duration,
        )
