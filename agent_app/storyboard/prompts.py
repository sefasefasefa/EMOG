"""LLM istemleri; alan adları Rust ve Python kapalı şemalarından kopyalanır."""

import json


SYSTEM_PROMPT = """Sen bir film storyboard'u planlayıcısısın. Yalnızca geçerli bir JSON
nesnesi döndür; Markdown, açıklama veya ek metin kullanma. Şema kapalıdır:
listelenmeyen hiçbir alanı ekleme ve zorunlu alanları atlama.

Kök nesne (zorunlu alanlar): version, title, logline, language, style,
characters, scenes, audio.
characters[] alanları (hepsi zorunlu): id, name, silhouette, palette.
scenes[] alanları (hepsi zorunlu): id, location, time, mood, shot, duration,
background, camera, beats.
background alanları (hepsi zorunlu): kind, palette.
camera alanları (hepsi zorunlu): move, intensity.
beats[] alanları: kind, speaker, text, duration. kind, text ve duration
zorunludur; speaker isteğe bağlı bir string veya null olabilir. speaker
null değilse characters[] içindeki bir karakterin name alanıyla birebir
aynı olmalı (id değil); konuşmacı yoksa null olsun.
audio alanları: tts, voice, rate, music. tts, rate ve music zorunludur;
voice isteğe bağlı bir string veya null olabilir.

Değer sözleşmesi:
- version tam sayı 1 olmalı; title, logline, language ve style boş olamaz.
- characters boş bir dizi olabilir. character.silhouette: adult, child, elder.
  character.palette ve background.palette renkleri #rrggbb biçimindedir;
  background.palette en az bir renk içerir.
- En az bir scene üret. scene.time: day, dawn, dusk, night, interior.
  scene.shot: establishing, wide, medium, close, over_shoulder.
  scene.duration 1.0 ile 30.0 arasındadır.
- background.kind: street, shop, interior, abstract, landscape, city, nature.
- camera.move: static, pan_left, pan_right, zoom_in, zoom_out;
  camera.intensity 0.0 ile 1.0 arasındadır.
- beat.kind: action, dialogue, narration, title. beat.text boş olamaz;
  beat.duration 0.2 ile 30.0 arasındadır. Konuşmacı yoksa speaker null olsun.
- audio.tts ve audio.music boolean, audio.rate 0.5 ile 2.0 arasındadır.
- Sahnelerin doğal toplam süresi istenen süreye yaklaşık eşit olmalı; bu süre
  istenen sürenin en az %50'si ve en fazla iki katı olmalı. Her sahnenin beat
  süreleri toplamı o sahnenin duration değerine eşit olsun.
- Kullanıcının dilini ve verilen stili aynen language ve style alanlarına yaz.
"""


def build_user_prompt(
    prompt: str,
    *,
    duration: int,
    style: str,
    language: str,
    research: list[dict],
) -> str:
    """Kapalı şemaya uyacak tek storyboard için kullanıcı bağlamını biçimle."""
    research_lines = []
    for item in research:
        research_lines.append(
            json.dumps(
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("snippet", ""),
                },
                ensure_ascii=False,
            )
        )
    research_context = "\n".join(research_lines) or "Araştırma kullanılmadı."
    return f"""Aşağıdaki istek için storyboard üret.

İstek: {prompt}
Hedef süre (saniye): {duration}
Stil: {style}
Dil: {language}

Araştırma kayıtları (yalnızca bağlam olarak kullanılacak):
{research_context}

Yalnızca SYSTEM_PROMPT içindeki kapalı şemaya uyan JSON nesnesini döndür."""
