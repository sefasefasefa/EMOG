# Studio Completion Status (2026-12-02)

Bu doküman EMOG Studio'nun mevcut yüzeyini, Chat↔Studio sözleşmesini,
sağlayıcı yetenek (capability) matrisini, doğrulama kurallarını, bilinen
sınırlamaları ve manuel smoke checklist'ini tek yerde toplar.

İlgili tasarım dokümanları:

- `docs/superpowers/specs/2026-11-18-chat-studio-unified-generation-design.md`
- `docs/superpowers/specs/2026-11-18-3d-scene-studio-mvp-design.md`
- `docs/superpowers/specs/2026-11-19-studio-chat-media-visibility-design.md`
- `docs/superpowers/specs/2026-11-18-video-generation-design.md`
- `docs/superpowers/specs/2026-11-18-complete-3d-cuts-design.md`

## 1. Yüzeyler ve rotalar

### Studio sayfası

- `GET /studio/` → `scene_views.studio_page` (auth gerekli).
- Sekmeler: `?tab=scene`, `?tab=media`. Medya sekmesi `?tab=media&mode=image|video|edit`
  ile ilgili forma odaklanır/scrool yapar.
- Chat tarafındaki Studio paneli `video/image/edit/song/movie` modlarını destekler;
  Studio medya formu `song` ve `movie` modlarını yerel/offline üretim hattına yönlendirir.

### Medya API'leri

| Alan | Rotalar |
|------|---------|
| Video | `api/video/`, `api/video/generate/`, `api/video/upload/`, `api/video/<job>/`, `api/video/<job>/edit/`, `api/video/<job>/download/` |
| Image | `api/image/`, `api/image/generate/`, `api/image/<job>/`, `api/image/<job>/download/` |

- Video ve image job'ları tek kaynak modeldir: `VideoJob` / `ImageJob`.
- API payload'ları `studio_url` (`/studio/?tab=media`) döndürür; Chat
  ekleri de aynı alanı taşır.

### 3D / sahne API'leri

| Alan | Rotalar |
|------|---------|
| Scene | `api/scenes/`, `api/scenes/<id>/` |
| Asset | `api/scenes/<id>/assets/` |
| Node | `api/scenes/<id>/nodes/`, `api/scenes/<id>/nodes/<node>/`, `.../action/` |
| Timeline | `api/scenes/<id>/timeline/`, `api/scenes/<id>/timeline/state/` |
| Entity | `api/entity-classes/`, `api/entity-classes/research/`, `<id>/research/`, `<id>/instantiate/`, `<id>/` |
| 3D job | `api/3d-jobs/`, `api/3d-jobs/<job>/`, `api/3d-jobs/<job>/run/` |
| Provider | `api/generation-providers/` |
| Learned knowledge | `api/learned-knowledge/entities/`, `.../entities/<id>/`, `.../video/` |

Yetkilendirme: tüm bu uçlar oturum ister. Sahne/sınıf/job kayıtları
kullanıcıya aittir; başka kullanıcının kaynağı `404` döner. Global
(`user=None`) learned-knowledge kayıtları herkese okunur.

## 2. Chat ↔ Studio sözleşmesi

- Chat, video/image üretiminde Studio ile **aynı** `VideoJob`/`ImageJob`
  kaydını kullanır; ayrı bir kopya üretmez.
- Belirsizlikte otomatik seçim yapılmaz; kullanıcıya soru sorulur
  (`pending_action`). Örnekler: sahne seçimi (`3d_upload`, `instantiate_entity_class`),
  video düzenleme kaynağı (`edit_video`).
- Pending action çözüldüğünde ilgili işlem (asset yerleştirme, instantiate,
  edit) çalışır ve `pending_action` temizlenir.
- Chat eki ve job payload'ı `studio_url` ile Studio'ya deep-link verir.

## 3. Sağlayıcı yetenek matrisi

`GET /api/generation-providers/` her sağlayıcı için `id`, `name`,
`available`, `modes`, `async_jobs`, `note` döner. Studio bu bilgiyi
kullanarak:

- `available=false` sağlayıcıları seçilemez (disabled) yapar ve nedenini gösterir.
- Provider değişince `mode` seçeneklerini o sağlayıcının `modes` listesine göre yeniler.
- Job kartında `pending`/`failed` işler için **çalıştır** (retry) bağlantısı sunar.

| Provider | Durum | Modlar |
|----------|-------|--------|
| `procedural` | Her zaman hazır | `procedural`, `text_to_3d` |
| `meshy` | `MESHY_API_KEY` + enabled ise hazır | `text_to_3d`, `image_to_3d` |
| `tripo` | `TRIPO_API_KEY` + enabled ise hazır | `text_to_3d`, `image_to_3d` |
| `external_text_to_3d` | Generic 3D config varsa hazır | `text_to_3d` |
| `external_image_to_3d` | Generic 3D config varsa hazır | `image_to_3d` |

Harici sağlayıcı yapılandırılmadıysa iş **sessizce düşmez**: 3D job
`failed` olur ve `error` açıklaması döner. Image tarafında harici
sağlayıcı başarısız/uygunsuzsa yerel fallback devreye girer ve
`job.meta.fallback_from`, `fallback_reason`, `provider_requested` ile
işaretlenir; Studio bu durumu kullanıcıya gösterir.

## 4. Doğrulama kuralları

### Sahne / node / timeline

- JSON gövde obje değilse boş obje kabul edilir (500 yerine kontrollü hata).
- Timeline `PUT` gövdesi boşsa veya `timeline` alanı obje değilse `400`.
- Timeline normalize edilir: `fps>=1`, `duration>=0.1`, keyframe `time`
  `[0, duration]` aralığına kırpılır, keyframe'ler sıralanır.
- Timeline state yanıtındaki `time` da normalize/kırpılmış değeri döner.
- Asset upload uzantı allowlist'i: `.glb`, `.gltf`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.bin`.
- Node `node_type` geçersizse `object`'e düşer; parent/asset başka sahne/kullanıcıya aitse yok sayılır.

### 3D job

- `provider` bilinen kümede olmalı: `procedural`, `meshy`, `tripo`,
  `external_text_to_3d`, `external_image_to_3d`, `generic`; değilse `400`.
- `mode` `SceneGenerationJob.MODE_CHOICES` içinde olmalı; değilse `400`.
- `scene_id` verilmişse kullanıcıya ait olmalı; değilse `404`.
- `entity_class_id` verilmişse kullanıcıya ait olmalı; değilse `404`.

### Video / image / scene upload

- Video upload/generate uzantı allowlist'i: `.mp4`, `.webm`, `.gif`, `.mov`,
  `.avi`, `.mkv`, `.m4v`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`; değilse `400`.
- Video upload/generate içerik sniffing: uzantı ile uyuşmayan/sahte içerik `400 invalid_file_content`.
- Scene asset upload: uzantı allowlist + glTF/PNG/JPEG/WEBP/`.bin` temel içerik sniffing (sahte dosya `400`).
- Video boyut limiti `VIDEO_GENERATION.max_upload` (varsayılan 100 MB); aşılırsa `413`.
- Video edit `instruction`/`prompt` boşsa `400`.
- Image generate prompt/eksik parametre hataları kontrollü JSON döner.
- Image generate `input_path`: public http(s) URL ise SSRF guard'dan geçer; aksi halde safe relative path olmalıdır.

### 3D input güvenliği

- `api/3d-jobs/` `input_path` yalnızca **herkese açık http(s) URL** kabul eder.
- Private/loopback/link-local/reserved/local hostname/IP'ler reddedilir (`400 invalid_input_path`).
- Remote 3D model indirmesinde (`scene_generation._download_to_media`) aynı guard uygulanır;
  redirect sonrası final URL tekrar kontrol edilir; 60 MB üstü indirme engellenir.

## 5. Bilinen sınırlamalar

- Upload sniffing hafif/format-bazlıdır (PIL + magic bytes); tam konteyner/codec doğrulaması değil.
- Scene `.bin` için sadece temel güvenlik sniffing var (script/markup reddi); tam binary schema doğrulaması yok.
- Node `components` ve timeline keyframe'leri için **minimal** şema doğrulaması var; tam kapsamlı JSON schema değil.
- Harici 3D/image/video sağlayıcıları yalnızca ortam değişkeni/config ile açılır;
  yoksa capability-gated "yapılandırılmadı" durumu gösterilir.
- `song/movie` yerel/offline üretimdir (slideshow/TTS/synth audio); harici müzik/film provider entegrasyonu yok.
- Studio 3D job tamamlandığında sahne polling ile sessiz yenilenir; manuel "sahne" bağlantısı da kalır.

## 6. Manuel smoke checklist

1. `manage.py check` temiz.
2. `/studio/?tab=media` açılır; image/video/edit modları forma odaklanır.
3. Image üret: harici sağlayıcı yoksa sonuç gelir ve fallback uyarısı görünür.
4. Video upload: geçerli dosya kabul, `.exe` reddedilir (`400`).
5. Video edit: boş instruction `400`, dolu instruction job üretir.
6. 3D panel: `api/generation-providers/` listesi görünür; hazır olmayan
   sağlayıcı seçilemez; provider değişince mode listesi değişir.
7. 3D job oluştur (procedural): job `pending/running` iken poll edilir;
   tamamlanınca çıktı/sahne bağlantısı görünür. Başarısız job "çalıştır" ile yeniden denenir.
8. Geçersiz 3D `mode`/`provider` `400` döner.
9. Chat'te "bunu 3D yap" → sahne yoksa soru sorulur; sahne seçilince asset yerleşir.
10. Chat'te video düzenleme birden fazla videoda belirsizse soru sorulur; seçim yapılınca edit çalışır.
11. Başka kullanıcının sahne/sınıf/job id'siyle API çağrısı `404` döner.

## 7. Test haritası

| Konu | Dosya |
|------|-------|
| Video job/servis | `agent_app/tests_video_generation.py`, `agent_app/tests_video_job.py` |
| Image servis/fallback | `agent_app/tests_image_generation.py` |
| Chat medya / pending action | `agent_app/tests_chat_media.py` |
| Sahne/node/timeline/asset API | `agent_app/tests_studio_scene_api.py` |
| Entity sınıf / 3D job API | `agent_app/tests_studio_entity_jobs_api.py` |
| Birleşik rotalar | `agent_app/tests_unified_routes.py` |
