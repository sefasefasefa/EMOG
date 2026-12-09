# EMOG Storyboard Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** "Video oluştur" isteği, pembe placeholder ekran yerine LLM'nin yazdığı (veya kullanıcının verdiği) senaryodan Rust motoruyla üretilen çok sahneli, TTS seslendirmeli ve altyazılı bir storyboard videosu üretsin; motor erişilemezse sahte başarı yerine net hata verilsin.

**Architecture:** İki parçalı. **Rust servisi** (`services/storyboard-engine/`, ayrı Cargo projesi) saf renderer'dır: storyboard JSON → tiny-skia ile CPU kare üretimi → ffmpeg → mp4 (+ Piper/SAPI TTS → wav → mux). **Django** beyindir: mevcut LLM istemcisiyle senaryo yazar, isteğe bağlı web araştırması yapar, Rust motoruna HTTP ile storyboard gönderir, `VideoJob` kaydını dürüst meta ile günceller. Mevcut `VideoProvider` mimarisi korunur; `storyboard` yeni bir sağlayıcı olarak eklenir ve öncelik sırasının başına gelir.

**Tech Stack:** Rust 1.100 stable MSVC (`axum 0.8`, `tokio 1`, `serde 1`/`serde_json 1`, `tiny-skia 0.12`, `ab_glyph 0.2`, `image 0.25`, `anyhow`/`thiserror`, `tracing`); Python 3 / Django (`requests>=2.31` — yeni bağımlılık yok, şema doğrulaması elle yazılır); ffmpeg 9.0.2 (`imageio-ffmpeg` paketli binary); Piper TTS (`piper_windows_amd64.zip` 21.4 MB + `tr_TR-dfki-medium` 60.3 MB).

**Spec:** `docs/superpowers/specs/2026-12-08-emog-storyboard-engine-design.md`

**Kapsam:** Bu plan yalnızca **Faz 1**'i (2D storyboard + TTS + altyazı + mp4 + Django entegrasyonu + dürüstlük düzeltmeleri) kapsar. Spec'teki **Faz 2 (3D render)** ve **Faz 3 (müzik/Piper kurulum süreci)** bu planın dışındadır; 3D için ayrı bir spec + plan yazılacaktır (storyboard sözleşmesi Faz 2'ye uyumlu tutulmuştur).

---

## Global Constraints

- Storyboard sözleşmesi sürümü **`version: 1`**; şema **kapalıdır**: bilinmeyen alan veya yanlış tip → red (Rust: `#[serde(deny_unknown_fields)]`, Python: elle yazılmış doğrulayıcı).
- Rust motoru **yalnızca `127.0.0.1`** adresine bind olur; isteklerde `X-Engine-Token` başlığı doğrulanır (token boşsa header zorunlu değildir ama `EMOG_STORYBOARD_ENGINE_TOKEN` üretimde tanımlıdır).
- Her üretilen video `meta.renderer` ile etiketlenir: `storyboard-2d` (bizim motorumuz) veya `placeholder-slideshow` (yalnızca renk+metin).
- Gerçek AI video üreticisi yoksa net `not_configured` → job `failed`; **sahte `completed` yok**.
- `nvidia` video sağlayıcısı artık sessizce yerel slideshow'a devretmez.
- Storyboard motoru erişilemiyorsa job `failed` + net hata; **pembe ekran üretilmez**.
- **Altyazı her zaman üretilir** (TTS olsa da olmasa da).
- TTS geri çağırma sırası: `piper` → `sapi` → `none`; kullanılan motor `meta.audio.engine` ile raporlanır.
- "Araştır" **varsayılan kapalıdır**; açmak için istekte `research: true`.
- Kullanıcı senaryo verirse **LLM'e gidilmez** (kullanıcının metni yeniden yazılmaz).
- Yeni endpoint'ler auth + ownership zorunlu; başka kullanıcının job'u **404**.
- Mevcut `/api/video/generate/`, `/api/scenes/*`, `/api/3d-jobs/*` davranışı bozulmaz; Studio formu ve chat yolu çalışmaya devam eder.
- Tam Django suite: mevcut **6 alakasız baseline hatası** dışında yeşil (`tests_admin_views.AdminViewTests.test_admin_nav_link_is_visible_only_for_privileged_users`, `tests_middleware.FeatureToggleMiddlewareTests.test_inactive_image_toggle_forbids_image_generation`, `tests_middleware.FeatureToggleMiddlewareTests.test_inactive_video_toggle_does_not_block_non_exact_video_path`, `tests_middleware.FeatureToggleMiddlewareTests.test_inactive_video_toggle_forbids_video_generation`, `tests_middleware.MaintenanceModeMiddlewareTests.test_non_staff_request_receives_503_maintenance_page`, `tests_neural_core.NeuralApiTests.test_neural_page_renders_for_authenticated_user`).
- `db.sqlite3` / `db.sqlite3-wal` / `db.sqlite3-shm` dosyalarına dokunulmaz; testler ayrı test DB'si kullanır.
- Windows ortamı: Rust MSVC; sistem ffmpeg yok → paketlenmiş `imageio-ffmpeg` binary kullanılır.
- Windows `PowerShell` yalnızca SAPI TTS geri çağırmasında **kısa ömürlü, beklenen** bir alt süreç olarak çalıştırılır; artık süreç bırakılmaz.

---

## Review Focus

1. **Motor çalışmıyorsa** Studio "Video üret" → pembe ekran yerine net hata; job `failed`, `error` dolu, `meta.not_configured=True`.
2. **LLM geçersiz JSON döndürürse** (eksik alan, bilinmeyen alan, bozuk tip) → video üretilmez, deterministik fallback'e düşülür ve `meta.plan.source == "llm_fallback"` kaydedilir; sessiz boş video yok.
3. **Türkçe karakterli metin** (ş, ğ, ı, İ, ç, ö, ü) altyazıda ve TTS metninde bozulmadan görünür; font dosyası yoksa render hata verir (sessiz boş kare yok).
4. **Aynı storyboard iki kez render edilirse** kareler birebir aynıdır (deterministik; rastgelelik/saat kaynağı kullanılmaz).
5. **Uzun süre isteği** (300 sn) kare sayısını patlatmaz; `fps` ve `frames` dürüst raporlanır (1 fps'e düşme olmaz).

---

## File Structure

**Rust motoru — `services/storyboard-engine/` (yeni, self-contained Cargo projesi)**

| Dosya | Sorumluluk |
|---|---|
| `Cargo.toml` | Crate tanımı ve sabitlenmiş bağımlılık sürümleri |
| `.gitignore` | `target/`, `vendor/` |
| `src/main.rs` | Binary: env'den config okur, sunucuyu başlatır |
| `src/lib.rs` | Kütüphane kökü; modülleri dışa açar (testler için) |
| `src/config.rs` | `Config` (bind, token, ffmpeg, font, TTS sırası, limitler) |
| `src/schema.rs` | Storyboard serde yapıları + kapalı şema doğrulama |
| `src/timeline.rs` | Beat→kare zamanlaması, sahne planı, kamera durumu |
| `src/render/mod.rs` | Kare çizimi orkestrasyonu |
| `src/render/palette.rs` | Saat/mood → renk paleti eşlemeleri |
| `src/render/background.rs` | Gökyüzü gradyanı, uzak/yakın siluet katmanları, zemin |
| `src/render/characters.rs` | Karakter siluetleri (palet + boy) |
| `src/render/captions.rs` | Başlık/diyalog altyazı düzeni ve metin rasterizasyonu |
| `src/render/frame.rs` | Tek kare → PNG baytları |
| `src/audio.rs` | TTS arka uçları (piper/sapi/none) + WAV birleştirme |
| `src/encode.rs` | ffmpeg ile mp4 üretimi ve ses mux |
| `src/job.rs` | `RenderJob` durum deposu ve ilerleme |
| `src/api.rs` | axum rotaları ve token doğrulama |
| `src/engine.rs` | Uçtan uca: şema → timeline → kareler → TTS → mp4 |
| `tests/fixtures/storyboard_valid.json` | **Tek** geçerli fixture (Rust + Python ortak kullanır) |
| `tests/fixtures/storyboard_invalid_unknown_field.json` | Reddedilmesi gereken fixture |
| `tests/api_contract.rs` | HTTP sözleşme testleri (canlı sunucu, rastgele port) |

**Django tarafı — `agent_app/`**

| Dosya | Sorumluluk |
|---|---|
| `agent_app/storyboard/__init__.py` | Paket işaretçisi |
| `agent_app/storyboard/schema.py` | Kapalı şema doğrulayıcı (`validate_storyboard`) |
| `agent_app/storyboard/prompts.py` | Senaryo yazma promptu (Türkçe, katı JSON) |
| `agent_app/storyboard/planner.py` | `plan_storyboard` — LLM / araştırma / kullanıcı senaryosu / fallback |
| `agent_app/storyboard/client.py` | `EngineClient` — Rust motoruna HTTP istemcisi |
| `agent_app/storyboard/provider.py` | `StoryboardProvider` (mevcut `VideoProvider` arayüzü) |
| `agent_app/tests_storyboard_engine.py` | Django testleri (şema, planner, client, provider, endpoint, dürüstlük) |

**Değiştirilecek mevcut dosyalar**

| Dosya | Değişiklik |
|---|---|
| `agent_app/video_generation.py` | `VideoProviderNotConfigured`, `StoryboardProvider` kaydı, dürüst meta yazımı, fps düzeltmesi |
| `agent_app/video_views.py` | `/api/video/generate/` yeni alanları (`storyboard_script`, `research`, `tts`, `voice`, `style`) |
| `agent_app/chat_media.py` | Video dalında dürüst mesaj (renderer/ses motoru) |
| `agent_app/templates/agent_app/studio.html` | Media → Video formuna senaryo/araştırma/TTS/üslup alanları + dürüst durum metni |
| `agent_app/views.py` | `_is_model_unavailable` → HTTP 410 da "kullanılamaz" sayılır |
| `emog_project/settings.py` | `VIDEO_GENERATION`: `storyboard` sağlayıcısı önceliği + motor URL/token ayarları; varsayılan LLM modeli |
| `.env.example` | `EMOG_STORYBOARD_*` değişkenleri + `NVIDIA_DEFAULT_MODEL` düzeltmesi |
| `scripts/setup_piper.ps1` | Piper + Türkçe ses modeli kurulumu (yeni) |
| `docs/superpowers/plans/2026-12-08-emog-storyboard-engine-plan.md` | Bu plan (görev takibi) |

---

## Task 1: LLM 410 düzeltmesi ve doğrulanmış varsayılan model

**Files:**
- Modify: `agent_app/views.py` (`_is_model_unavailable`, ~781-789)
- Modify: `emog_project/settings.py` (`NVIDIA_TASK_MODELS` varsayılanı, ~455-470)
- Modify: `.env.example`
- Test: `agent_app/tests_storyboard_engine.py` (yeni dosya, bu görevde sadece LLM testleri)

**Interfaces:**
- Consumes: mevcut `agent_app.views.llm_create_resilient(**kwargs)`, `settings.NVIDIA_TASK_MODELS`
- Produces: `_is_model_unavailable(exc) -> bool` artık HTTP 410'ı da yakalar; varsayılan model `nvidia/nemotron-3-ultra-550b-a55b`

- [ ] **Step 1: Failing test yaz** — `agent_app/tests_storyboard_engine.py`:

```python
class LlmModelAvailabilityTests(SimpleTestCase):
    def test_gone_error_counts_as_model_unavailable(self):
        exc = RuntimeError("Error code: 410 - model has been retired")
        self.assertTrue(views._is_model_unavailable(exc))

    def test_rate_limit_is_not_model_unavailable(self):
        self.assertFalse(views._is_model_unavailable(RuntimeError("429 Too Many Requests")))
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_storyboard_engine.LlmModelAvailabilityTests -v 2`
Expected: FAIL — `test_gone_error_counts_as_model_unavailable` (410 yakalanmıyor).

- [ ] **Step 3: Düzelt** — `agent_app/views.py::_is_model_unavailable` içine `"410" in msg` ve `"gone" in msg` koşullarını ekle (mevcut `or` zincirine). `emog_project/settings.py`'de `NVIDIA_TASK_MODELS` varsayılanlarını `nvidia/nemotron-3-super-120b-a12b` yerine `nvidia/nemotron-3-ultra-550b-a55b` yap; `NVIDIA_FASTEST_MODEL`/`CHAT_FAST_MODEL` için `nvidia/nemotron-3.5-bolt-e4b` kullan (ikisi de canlıda HTTP 200 doğrulandı). `.env.example`'ta `NVIDIA_DEFAULT_MODEL` satırını güncelle.

- [ ] **Step 4: Testin geçtiğini doğrula**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_storyboard_engine.LlmModelAvailabilityTests -v 2`
Expected: PASS (2 test).

- [ ] **Step 5: Commit**

```bash
git add agent_app/views.py emog_project/settings.py .env.example agent_app/tests_storyboard_engine.py
git commit -m "fix(llm): treat HTTP 410 as unavailable model and use a live model"
```

---

## Task 2: Rust proje iskeleti, config ve `/v1/health`

**Files:**
- Create: `services/storyboard-engine/Cargo.toml`, `.gitignore`, `src/main.rs`, `src/lib.rs`, `src/config.rs`, `src/api.rs`
- `.gitignore` (proje-yerel) içeriği tam olarak: `target/` ve `vendor/` — Rust derleme çıktısı ve Piper indirmeleri (21 MB + 60 MB) repoya **giremez**; kök `.gitignore` bu görevde değiştirilmez.
- Test: `services/storyboard-engine/src/config.rs` içine `#[cfg(test)] mod tests`

**Interfaces:**
- Produces:
  - `Config { bind: SocketAddr, token: Option<String>, ffmpeg: Option<PathBuf>, font: Option<PathBuf>, piper_dir: PathBuf, max_duration: u32, max_frames: u32 }`
  - `Config::from_env() -> Config`
  - `Config::ffmpeg_path(&self) -> Option<PathBuf>` — **yetkili yol kuralı:** `EMOG_STORYBOARD_FFMPEG` **ayarlandıysa yetkilidir** — dosya mevcutsa o yol döner, **yoksa `None`** döner (sessizce başka bir binary'ye düşmez; Task 7 `FfmpegMissing` → net hata). `EMOG_STORYBOARD_FFMPEG` **ayarlandı değilse**: PATH'te `ffmpeg`/`ffmpeg.exe` taranır → bulunamazsa crate konumundan **türetilen** yol denenir (`<repo_root>/.venv/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe`; kod sabit yol hard-code etmez, `CARGO_MANIFEST_DIR`'dan türetir). Bu kural, `ffmpeg_path()`'nin ortamdan bağımsız ve testlerde deterministik olmasını sağlar.
  - `storyboard_engine::api::health_response(&Config) -> serde_json::Value` → `{"ok":true,"version":"0.1.0","renderer":"storyboard-2d","ffmpeg":<bool>,"tts":[],"max_duration":<u32>}` — **dürüstlük:** `ffmpeg` **gerçek tespitten** (`config.ffmpeg_path().is_some()`), `max_duration` **config'den** gelir; hiçbiri sabit yazılmaz. `tts` listesi **gerçekten tespit edilmiş** motorları içerir — TTS tespiti Task 8'de gelene kadar **boş listir** (`["piper","sapi"]` gibi uydurma değerler yasaktır). `version` sabiti `crate::VERSION`'dan okunur.

- [ ] **Step 1: Cargo projesini oluştur**

```bash
cargo new --lib --vcs none services/storyboard-engine
```
`--vcs none` zorunludur: iç içe git deposu oluşturulmaz (worktree içinde ayrı repo, commit'leri bozar).
Ayrıca `services/storyboard-engine/.gitignore` dosyası oluştur ve içine tam olarak `target/` ve `vendor/` yaz.
Sonra `Cargo.toml`'u şu bağımlılıklarla sabitle (sürümler canlı crates.io'dan doğrulandı):
`axum = "0.8"`, `tokio = { version = "1", features = ["full"] }`, `serde = { version = "1", features = ["derive"] }`, `serde_json = "1"`, `tiny-skia = "0.12"`, `ab_glyph = "0.2"`, `image = { version = "0.25", features = ["png"] }`, `anyhow = "1"`, `thiserror = "2"`, `tracing = "0.1"`, `tracing-subscriber = "0.3"`, `tower-http = { version = "0.7", features = ["trace"] }`.
`[lib] name = "storyboard_engine"`, `[[bin]] name = "storyboard-engine"`, `edition = "2021"`.

- [ ] **Step 2: Failing test yaz** — `src/config.rs`:

```rust
#[test]
fn config_reads_bind_and_limits_from_env() {
    // EMOG_STORYBOARD_BIND=127.0.0.1:9999, EMOG_STORYBOARD_MAX_DURATION=42
    let cfg = Config::from_env_with(|k| match k {
        "EMOG_STORYBOARD_BIND" => Some("127.0.0.1:9999".into()),
        "EMOG_STORYBOARD_MAX_DURATION" => Some("42".into()),
        _ => None,
    });
    assert_eq!(cfg.bind.port(), 9999);
    assert_eq!(cfg.max_duration, 42);
}

#[test]
fn ffmpeg_path_prefers_explicit_env() { /* EMOG_STORYBOARD_FFMPEG doluysa o yol döner (yol mevcut değilse None) */ }
```

- [ ] **Step 3: Testin başarısız olduğunu doğrula**

Run: `cargo test --manifest-path services/storyboard-engine/Cargo.toml`
Expected: FAIL — `Config` tanımsız.

- [ ] **Step 4: Uygula** — `src/config.rs`: `Config::from_env()` (gerçek `std::env`), `Config::from_env_with(lookup: impl Fn(&str) -> Option<String>)` (test için). `src/lib.rs`: `pub mod config; pub mod api;` + `pub const VERSION: &str = "0.1.0";`. `src/api.rs`: `health_response(&Config) -> serde_json::Value` ve `pub fn router(state: AppState) -> axum::Router` (şimdilik sadece `GET /v1/health`). `src/main.rs`: config yükle, `axum::serve` ile `EMOG_STORYBOARD_BIND` adresinde dinle, `tracing_subscriber` ile log.

- [ ] **Step 5: Testin geçtiğini doğrula**

Run: `cargo test --manifest-path services/storyboard-engine/Cargo.toml`
Expected: PASS.

> Not: Sonraki Rust görevlerinde kullanılacak `test_config()` yardımcı fonksiyonu (`Config { bind: 127.0.0.1:0, token: None, ffmpeg: None, font: None, piper_dir: PathBuf::from("C:/yok"), max_duration: 300, max_frames: 3600 }`) bu görevde `src/config.rs` test modülünde `pub(crate)` olarak tanımlanır ve sonraki görevler aynı dosyadan kullanır.

- [ ] **Step 6: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): scaffold Rust storyboard engine service"
```

---

## Task 3: Rust storyboard şeması (kapalı) ve fixture'lar

**Files:**
- Create: `services/storyboard-engine/src/schema.rs`, `services/storyboard-engine/tests/fixtures/storyboard_valid.json`, `services/storyboard-engine/tests/fixtures/storyboard_invalid_unknown_field.json`
- Test: `services/storyboard-engine/src/schema.rs` içinde `#[cfg(test)] mod tests`

**Interfaces:**
- Produces (sözleşme — Python tarafı bunun birebir aynısını uygular):
  - `Storyboard { version: u32, title: String, logline: String, language: String, style: String, characters: Vec<Character>, scenes: Vec<Scene>, audio: AudioSpec }`
  - `Character { id: String, name: String, silhouette: String, palette: String }` — `silhouette ∈ {adult, child, elder}`, `palette` = `#rrggbb`
  - `Scene { id: String, location: String, time: String, mood: String, shot: String, duration: f32, background: Background, camera: Camera, beats: Vec<Beat> }` — `time ∈ {day, dawn, dusk, night, interior}`, `shot ∈ {establishing, wide, medium, close, over_shoulder}`, `duration ∈ [1.0, 30.0]`
  - `Background { kind: String, palette: Vec<String> }` — `kind ∈ {street, shop, interior, abstract, landscape, city, nature}`
  - `Camera { #[serde(rename = "move")] move_kind: String, intensity: f32 }` — `move_kind ∈ {static, pan_left, pan_right, zoom_in, zoom_out}`, `intensity ∈ [0.0, 1.0]`
  - `Beat { kind: String, speaker: Option<String>, text: String, duration: f32 }` — `kind ∈ {action, dialogue, narration, title}`, `text` boş olamaz, `duration ∈ [0.2, 30.0]`
  - `AudioSpec { tts: bool, voice: Option<String>, rate: f32, music: bool }` — `rate ∈ [0.5, 2.0]`
  - `pub fn parse_storyboard(json: &str) -> Result<Storyboard, SchemaError>`
  - `pub fn validate_storyboard(sb: &Storyboard) -> Result<(), SchemaError>`

- [ ] **Step 1: Fixture'ları yaz** — `storyboard_valid.json`: 2 karakter (`c1` Ali/adult/#2f3e46, `c2` Ayşe/adult/#8a4b3f), 2 sahne (s1 `shop`/`dawn`/`establishing`/`pan_right`, s2 `street`/`night`/`medium`/`zoom_in`), her sahnede 2-3 beat (bir `dialogue` beat'i Türkçe karakterli: `"Sabah şafağı, Ali tezgâhı siliyor."`), `audio: {"tts": true, "voice": null, "rate": 1.0, "music": false}`. `storyboard_invalid_unknown_field.json`: valid fixture'ın kopyası + kök seviyesinde `"extra": 1`.

- [ ] **Step 2: Failing test yaz** — `src/schema.rs`:

```rust
#[test]
fn valid_fixture_parses() {
    let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
    assert_eq!(sb.version, 1);
    assert_eq!(sb.scenes.len(), 2);
    assert_eq!(sb.scenes[0].beats[1].text, "Sabah şafağı, Ali tezgâhı siliyor.");
}

#[test]
fn unknown_field_is_rejected() {
    let err = parse_storyboard(include_str!("../tests/fixtures/storyboard_invalid_unknown_field.json")).unwrap_err();
    assert!(matches!(err, SchemaError::UnknownField { .. }));
}

#[test]
fn bad_enum_is_rejected() {
    let mut v: serde_json::Value = serde_json::from_str(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
    v["scenes"][0]["time"] = serde_json::Value::String("noontime".into());
    assert!(matches!(parse_storyboard(&v.to_string()), Err(SchemaError::InvalidValue { .. })));
}

#[test]
fn empty_scenes_is_rejected() { /* "scenes": [] → InvalidValue */ }
```

- [ ] **Step 3: Testin başarısız olduğunu doğrula**

Run: `cargo test --manifest-path services/storyboard-engine/Cargo.toml`
Expected: FAIL — modül/parse yok.

- [ ] **Step 4: Uygula** — `src/schema.rs`: tüm struct'larda `#[serde(deny_unknown_fields)]`; `SchemaError { UnknownField { path, field }, InvalidType { path, expected }, InvalidValue { path, message }, MissingField { path } }` (`thiserror`); `parse_storyboard` önce `serde_json::from_str` (bilinmeyen alan → `UnknownField`), sonra `validate_storyboard` (enum/aralık/boşluk kontrolleri).

- [ ] **Step 5: Testin geçtiğini doğrula**

Run: `cargo test --manifest-path services/storyboard-engine/Cargo.toml`
Expected: PASS (4 test).

- [ ] **Step 6: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): closed storyboard schema with shared fixtures"
```

---

## Task 4: Python storyboard şeması ve Rust ile parity

**Files:**
- Create: `agent_app/storyboard/__init__.py`, `agent_app/storyboard/schema.py`
- Modify: `agent_app/tests_storyboard_engine.py` (bu görevdeki testler)
- Fixture okuma: `services/storyboard-engine/tests/fixtures/storyboard_valid.json` (aynı dosya)

**Interfaces:**
- Consumes: Task 3'teki sözleşme (aynı alan adları/enum değerleri)
- Produces:
  - `STORYBOARD_VERSION = 1`
  - `class StoryboardError(ValueError)` — `__init__(self, message: str, path: str = "")`
  - `def validate_storyboard(data: Any) -> dict` — geçerli dict'i normalize ederek döndürür, hata halinde `StoryboardError` yükseltir (bilinmeyen alan → `StoryboardError`; tip/enum/aralık hatası → `StoryboardError`)

- [ ] **Step 1: Failing test yaz** — `agent_app/tests_storyboard_engine.py`:

```python
# agent_app/tests_storyboard_engine.py -> parents[0]=agent_app, parents[1]=depo koku
FIXTURE_DIR = Path(__file__).resolve().parents[1] / "services" / "storyboard-engine" / "tests" / "fixtures"

class StoryboardSchemaTests(SimpleTestCase):
    def test_valid_fixture_is_accepted(self):
        data = json.loads((FIXTURE_DIR / "storyboard_valid.json").read_text(encoding="utf-8"))
        self.assertEqual(validate_storyboard(data)["version"], 1)

    def test_unknown_field_is_rejected(self):
        data = json.loads((FIXTURE_DIR / "storyboard_invalid_unknown_field.json").read_text(encoding="utf-8"))
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)

    def test_bad_type_is_rejected(self):
        with self.assertRaises(StoryboardError):
            validate_storyboard({"version": 1, "scenes": "not-a-list"})

    def test_invalid_enum_is_rejected(self):
        data = json.loads((FIXTURE_DIR / "storyboard_valid.json").read_text(encoding="utf-8"))
        data["scenes"][0]["time"] = "noontime"
        with self.assertRaises(StoryboardError):
            validate_storyboard(data)
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_storyboard_engine.StoryboardSchemaTests -v 2`
Expected: FAIL — `agent_app.storyboard` modülü yok.

- [ ] **Step 3: Uygula** — `agent_app/storyboard/schema.py`: `film_planner.py::_manual_schema_validate` desenini örnek alan **bağımlılıksız** elle doğrulayıcı yaz. Her nesne için izinli anahtar kümesi tanımla; kök izinli anahtarlar: `version, title, logline, language, style, characters, scenes, audio`; sahne: `id, location, time, mood, shot, duration, background, camera, beats`; beat: `kind, speaker, text, duration`; karakter: `id, name, silhouette, palette`; arka plan: `kind, palette`; kamera: `move, intensity`; audio: `tts, voice, rate, music`. Enum/aralık değerleri Task 3 ile **birebir aynı**. `bool` tipi `int` sayılmamalı (`isinstance(x, bool)` ayrı kontrol).

  **Task 3 ile birebir paylaşılan ek kurallar (Task 3 incelemesinde eklendi — Python tarafı da aynı olmalı):**
  - `version` tam olarak `1` olmalı.
  - Gerekli **tüm metin** alanları boş/boşluk olamaz: `title`, `logline`, `language`, `style`, `characters[].id`, `characters[].name`, `scenes[].id`, `scenes[].location`, `scenes[].mood`, `scenes[].shot`, `beats[].text`.
  - `scenes` **boş olamaz**; `characters` boş olabilir.
  - `background.palette` **en az bir renk** içermeli; her renk `#rrggbb` biçiminde.
  - `characters[].palette` `#rrggbb` biçiminde.
  - Aralıklar (dahil): `scenes[].duration` ∈ [1.0, 30.0], `beats[].duration` ∈ [0.2, 30.0], `camera.intensity` ∈ [0.0, 1.0], `audio.rate` ∈ [0.5, 2.0].

- [ ] **Step 4: Testin geçtiğini doğrula**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_storyboard_engine.StoryboardSchemaTests -v 2`
Expected: PASS (4 test).

- [ ] **Step 5: Commit**

```bash
git add agent_app/storyboard agent_app/tests_storyboard_engine.py
git commit -m "feat(film): python storyboard schema mirroring the engine contract"
```

---

## Task 5: Rust timeline (sahne/beat/kamera)

**Files:**
- Create: `services/storyboard-engine/src/timeline.rs`
- Test: aynı dosyada `#[cfg(test)] mod tests`

**Interfaces:**
- Consumes: `schema::Storyboard`
- Produces:
  - `FrameSlot { scene_index: usize, beat_index: Option<usize>, progress: f32 }` — `progress` beat içindeki normalize konum
  - `ScenePlan { scene_index: usize, start_frame: usize, end_frame: usize }`
  - `CameraState { scale: f32, offset_x: f32, offset_y: f32 }`
  - `pub fn build_timeline(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<FrameSlot>`
  - `pub fn scene_plans(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<ScenePlan>`
  - `pub fn camera_at(sb: &Storyboard, scene_index: usize, progress: f32) -> CameraState`

- [ ] **Step 1: Failing test yaz**

```rust
#[test]
fn timeline_covers_every_frame() {
    let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
    let slots = build_timeline(&sb, 24, 240);
    assert_eq!(slots.len(), 240);
}

#[test]
fn beats_are_mapped_to_frames_in_order() {
    // s1 beats: 3 beat → ilk kareler beat_index 0,1,2 sırasıyla
}

#[test]
fn camera_pan_changes_offset_over_progress() {
    // camera.move = "pan_right" → progress 0'da offset_x < progress 1'deki değer
}

#[test]
fn zoom_in_increases_scale() {
    // camera.move = "zoom_in" → progress 1.0'da scale > progress 0.0'daki scale
}
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → FAIL (modül yok).

- [ ] **Step 3: Uygula** — Beat sürelerinin toplamı `total_frames / fps` süresini aşarsa orantılı kırp; kalan kareler son sahneye dağıtılır. `camera_at`: `static` → `scale=1.0, offset=0`; `pan_left/right` → `offset_x = ±intensity * 0.25 * progress`; `zoom_in/out` → `scale = 1.0 + intensity * 0.3 * progress` (out: `1.0 - intensity * 0.2 * progress`, minimum 0.8).

- [ ] **Step 4: Testin geçtiğini doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → PASS.

- [ ] **Step 5: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): storyboard timeline and camera motion"
```

---

## Task 6: Rust 2D kare render (deterministik)

**Files:**
- Create: `services/storyboard-engine/src/render/mod.rs`, `palette.rs`, `background.rs`, `characters.rs`, `captions.rs`, `frame.rs`
- Test: `src/render/frame.rs` içinde `#[cfg(test)] mod tests`

**Interfaces:**
- Consumes: `schema::Storyboard`, `timeline::{FrameSlot, camera_at}`, `config::Config` (font yolu)
- Produces:
  - `pub struct RenderConfig { pub width: u32, pub height: u32, pub fps: u32, pub font_path: Option<PathBuf> }`
  - `pub fn render_frame(sb: &Storyboard, slot: &FrameSlot, cfg: &RenderConfig) -> Result<Vec<u8>, RenderError>` — PNG baytları döner
  - `pub fn find_font(configured: Option<&Path>) -> Option<PathBuf>` — sıra: yapılandırılmış yol → `C:\Windows\Fonts\segoeui.ttf` → `C:\Windows\Fonts\arial.ttf` → `C:\Windows\Fonts\tahoma.ttf`
  - `RenderError { FontMissing, DrawFailed }`

**Kurallar:** Zemin/şekil çeşitliliği **yalnızca** `scene.id` + `scene.location` metninden türetilen deterministik bir hash'ten gelir (rastgelelik/saat yok). Palet `time`/`mood`/`background.palette` ile belirlenir. Türkçe metin `ab_glyph` ile rasterize edilir; font yoksa `RenderError::FontMissing` döner (sessiz boş kare yok).

- [ ] **Step 1: Failing test yaz**

```rust
#[test]
fn render_is_deterministic() {
    let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
    let slot = FrameSlot { scene_index: 0, beat_index: Some(0), progress: 0.5 };
    let cfg = RenderConfig { width: 320, height: 240, fps: 24, font_path: None };
    let a = render_frame(&sb, &slot, &cfg).unwrap();
    let b = render_frame(&sb, &slot, &cfg).unwrap();
    assert_eq!(a, b);
}

#[test]
fn frame_is_not_flat_color() {
    // PNG çöz → en az 8 farklı renk sayısı (tek renk yasak)
}

#[test]
fn turkish_caption_changes_pixels() {
    // aynı kare, beat metni "ĞÜŞİÖÇ" içeren metinle → piksel farkı > 0
}

#[test]
fn missing_font_is_an_error() {
    // font_path = Some(yok olan yol) + find_font None → RenderError::FontMissing
}
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → FAIL.

- [ ] **Step 3: Uygula** — `palette.rs`: `time` → gökyüzü gradyanı renkleri (`day`, `dawn`, `dusk`, `night`, `interior`). `background.rs`: dikey gradyan + uzak siluet katmanı (binalar/dağ/tezgâh) + zemin bandı; `background.kind` siluet şeklini belirler. `characters.rs`: `silhouette` boyuna göre (adult/child/elder) basit insan silueti, `palette` rengiyle. `captions.rs`: alt bantta beat metni (dialogue → `"Ad: metin"`), `title` beat'i → üst ortada büyük başlık; metin `ab_glyph` ile ölçülüp satır kaydırılır. `frame.rs`: `tiny_skia::Pixmap` üzerine çiz, `image` ile PNG encode.

- [ ] **Step 4: Testin geçtiğini doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → PASS.

- [ ] **Step 5: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): deterministic 2D storyboard frame renderer"
```

---

## Task 7: Rust ffmpeg ile mp4 üretimi (uçtan uca)

**Files:**
- Create: `services/storyboard-engine/src/encode.rs`
- Test: `src/encode.rs` içinde `#[cfg(test)] mod tests`

**Interfaces:**
- Consumes: `config::Config::ffmpeg_path()`, kare PNG dosyalarının dizini
- Produces:
  - `pub fn encode_video(frames_dir: &Path, fps: u32, out_path: &Path, ffmpeg: &Path) -> Result<(), EncodeError>`
  - `pub fn mux_audio(video: &Path, wav: &Path, out_path: &Path, ffmpeg: &Path) -> Result<(), EncodeError>`
  - `EncodeError { FfmpegMissing, FfmpegFailed { code: Option<i32>, stderr: String } }`

**ffmpeg komutları (sabit şablon, kullanıcı metni komuta girmez):**
- Video: `ffmpeg -y -framerate {fps} -i {frames_dir}/%06d.png -c:v libx264 -pix_fmt yuv420p -movflags +faststart {out}`
- Ses: `ffmpeg -y -i {video} -i {wav} -c:a aac -shortest {out}`

**Kare dosyası adlandırma (sözleşme):** kareler `{frames_dir}/%06d.png` biçiminde **sıfır dolgulu 6 hane** adla yazılır (`000000.png`, `000001.png`, …). `encode_video` bu adlandırmayı varsayar; test de kareleri bu adla yazmalıdır.

- [ ] **Step 1: Failing test yaz**

```rust
#[test]
fn encode_writes_playable_mp4() {
    let ffmpeg = test_ffmpeg_path();                 // EMOG_STORYBOARD_FFMPEG ile bulunur; yoksa test skip edilir
    let dir = tempdir(); let frames = dir.join("frames"); fs::create_dir_all(&frames).unwrap();
    // 3 kare PNG yaz (render_frame çıktısı), sonra encode_video
    encode_video(&frames, 24, &dir.join("out.mp4"), &ffmpeg).unwrap();
    assert!(dir.join("out.mp4").metadata().unwrap().len() > 1000);
    // doğrulama: ffmpeg -v error -i out.mp4 -f null -  → exit code 0
}

#[test]
fn missing_ffmpeg_is_reported() {
    let err = encode_video(&dir, 24, &out, Path::new("C:/yok/ffmpeg.exe")).unwrap_err();
    assert!(matches!(err, EncodeError::FfmpegMissing));
}
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → FAIL.

- [ ] **Step 3: Uygula** — `std::process::Command` ile çağrı; stderr toplanır; sıfır olmayan çıkış kodu → `EncodeError::FfmpegFailed`. `ffmpeg` yolu yoksa `FfmpegMissing` (sahte dosya yazılmaz).

- [ ] **Step 4: Testin geçtiğini doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → PASS.

- [ ] **Step 5: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): encode storyboard frames to mp4 with ffmpeg"
```

---

## Task 8: Rust TTS (piper → sapi → none) ve ses mux

**Files:**
- Create: `services/storyboard-engine/src/audio.rs`
- Test: `src/audio.rs` içinde `#[cfg(test)] mod tests`

**Interfaces:**
- Consumes: `config::Config` (`piper_dir`, `tts` sırası), `timeline::FrameSlot` listesi ve beat metinleri
- Produces:
  - `pub enum TtsEngine { Piper, Sapi, None }` — `Display` → `"piper" | "sapi" | "none"`
  - `pub struct TtsClip { pub text: String, pub start: f32, pub duration: f32 }`
  - `pub fn available_engines(config: &Config) -> Vec<TtsEngine>` — piper: `piper_dir/piper.exe` **ve** `piper_dir/models/tr_TR-dfki-medium.onnx` varsa; sapi: Windows'ta `powershell.exe` mevcutsa
  - `pub fn synthesize(clips: &[TtsClip], config: &Config) -> Result<(Vec<u8>, TtsEngine), AudioError>` — WAV baytları + kullanılan motor
  - `AudioError { TtsFailed { engine: TtsEngine, detail: String }, NoEngine }`

**Piper çağrısı:** `piper.exe --model {model} --output_file {tmp.wav}`; metin **stdin**'den yazılır; süreç `wait()` ile beklenir (artık süreç kalmaz). **SAPI çağrısı:** `powershell.exe -NoProfile -NonInteractive -Command "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile('{tmp}'); $s.Speak('{escaped_text}')"` — metin tek tırnakla kaçırılır, süreç beklenir. **none:** sessiz WAV (doğru uzunlukta, 16-bit PCM 44.1 kHz mono).

- [ ] **Step 1: Failing test yaz**

```rust
#[test]
fn no_engine_yields_silent_wav() {
    let cfg = Config { piper_dir: PathBuf::from("C:/yok"), ..test_config() };
    let (wav, engine) = synthesize(&[TtsClip { text: "Merhaba".into(), start: 0.0, duration: 1.0 }], &cfg).unwrap();
    assert_eq!(engine, TtsEngine::None);
    assert_eq!(&wav[0..4], b"RIFF");
}

#[test]
fn piper_is_used_when_installed() {
    // piper_dir vendor/piper içinde piper.exe + model varsa → engine == Piper
    // (Piper kurulu değilse test skip edilir)
}

#[test]
fn sapi_is_used_when_piper_missing() {
    // piper yok, Windows → engine == Sapi (skip: Windows dışı)
}
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → FAIL.

- [ ] **Step 3: Uygula** — WAV yazımı elle (PCM 16-bit, 44.1 kHz, mono): başlık 44 bayt + numune verisi; klip sessizlikleri `start`/`duration` ile yerleştirilir.

- [ ] **Step 4: Testin geçtiğini doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → PASS.

- [ ] **Step 5: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): TTS narration with piper/sapi/none fallback"
```

---

## Task 9: Rust render API'si, job deposu ve token doğrulama

**Files:**
- Create: `services/storyboard-engine/src/job.rs`, `src/engine.rs`
- Modify: `services/storyboard-engine/src/api.rs`
- Test: `services/storyboard-engine/tests/api_contract.rs`

**Interfaces:**
- Consumes: Task 3-8 modülleri
- Produces:
  - `pub struct RenderJob { pub id: String, pub status: String, pub progress: u8, pub error: Option<String>, pub output: Option<PathBuf>, pub manifest: Option<serde_json::Value> }` — status ∈ `queued|running|completed|failed`
  - `pub struct JobStore { inner: Mutex<HashMap<String, RenderJob>> }` — `new()`, `insert`, `get`, `update`
  - `pub struct AppState { pub config: Config, pub jobs: Arc<JobStore> }`
  - `pub fn router(state: AppState) -> axum::Router`
  - `POST /v1/render` gövdesi: `{"storyboard": {...}, "fps": 24, "width": 1920, "height": 1080}` → **202** `{"job_id": "..."}`
  - `GET /v1/render/{id}` → **200** `{"status": "...", "progress": 0..100, "error": null, "manifest": {...}}`
  - `GET /v1/render/{id}/video` → **200** `video/mp4` (hazır değilse **409**)
  - `GET /v1/voices` → **200** `{"engines": [...], "voices": [{"id": "...", "engine": "..."}]}`
  - Token doğrulama: `X-Engine-Token` başlığı `config.token` ile eşleşmiyorsa **401**
  - `engine.rs`: `pub async fn run_render(state: AppState, job_id: String, storyboard: Storyboard, fps: u32, width: u32, height: u32) -> ()` — kareleri geçici dizine yazar, `encode_video`, `synthesize` + `mux_audio`, manifest yazar (`renderer`, `fps`, `frames`, `duration`, `audio.engine`, `storyboard`)

- [ ] **Step 1: Failing test yaz** — `tests/api_contract.rs`:

```rust
#[tokio::test]
async fn render_endpoint_returns_job_and_video() {
    let state = test_state();
    let app = storyboard_engine::api::router(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    // POST /v1/render → 202 + job_id
    // GET /v1/render/{id} → completed
    // GET /v1/render/{id}/video → 200, "ftyp" magic
}

#[tokio::test]
async fn wrong_token_is_rejected() {
    // X-Engine-Token: yanlış → 401
}

#[tokio::test]
async fn invalid_storyboard_is_rejected() {
    // bilinmeyen alanlı storyboard → 400 ve job oluşturulmaz
}
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → FAIL.

- [ ] **Step 3: Uygula** — `api.rs`: `axum::extract::State`, `Path`, `Json`; token katmanı `middleware::from_fn`; `engine.rs`: işi `tokio::task::spawn_blocking` ile çalıştır, ilerlemeyi `JobStore` üzerinden güncelle (0→10 şema, 10→60 kareler, 60→85 ses, 85→100 mux).

- [ ] **Step 4: Testin geçtiğini doğrula** — `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → PASS.

- [ ] **Step 5: Commit**

```bash
git add services/storyboard-engine
git commit -m "feat(engine): HTTP render API with job tracking and token auth"
```

---

## Task 10: Piper kurulum scripti (Windows) ve Türkçe ses modeli

**Files:**
- Create: `scripts/setup_piper.ps1`
- Create (runtime, **gitignored**): `services/storyboard-engine/vendor/piper/` (`piper.exe`, `espeak-ng.dll`, `espeak-ng-data/`, `onnxruntime.dll`, `piper_phonemize.dll`, `libtashkeel_model.ort`) ve `services/storyboard-engine/vendor/piper/models/tr_TR-dfki-medium.onnx` + `.onnx.json`
- Test: scriptin çalıştırılması ve `GET /v1/voices` çıktısının `piper` göstermesi

**Kaynaklar (canlı doğrulandı):**
- `https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip` (21.4 MB; içinde `piper/piper.exe`, `espeak-ng-data/`, `onnxruntime.dll`, `piper_phonemize.dll`, `libtashkeel_model.ort`)
- `https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx` (60.3 MB)
- `https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx.json`

- [ ] **Step 1: Scripti yaz** — `scripts/setup_piper.ps1`: hedef `services/storyboard-engine/vendor/piper`; zip'i indir, `piper/` içeriğini hedefe kopyala; model dosyalarını `models/` altına indir; boyut doğrulaması (onnx > 50 MB, exe > 100 KB) ve `piper.exe --help` çalıştırma; hata halinde açık mesaj + `exit 1`. İndirme `Invoke-WebRequest -UseBasicParsing` ile; tekrar çalıştırılabilir (var olan dosyaları atlar).

- [ ] **Step 2: Scripti çalıştır**

Run: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup_piper.ps1`
Expected: `piper.exe` + `tr_TR-dfki-medium.onnx` indirilir; "Piper kurulumu tamamlandı" çıktısı.

- [ ] **Step 3: Sesi doğrula**

Run: `& 'services/storyboard-engine/vendor/piper/piper.exe' --model 'services/storyboard-engine/vendor/piper/models/tr_TR-dfki-medium.onnx' --output_file "$env:TEMP\emog-piper-test.wav"` (stdin: "Merhaba, bu bir sestir.")
Expected: WAV dosyası oluşur (> 10 KB).

- [ ] **Step 4: Ignore kurallarını doğrula** — `services/storyboard-engine/.gitignore` (Task 2'de oluşturuldu) `target/` ve `vendor/` satırlarını içermelidir. Kök `.gitignore` **değiştirilmez**. Doğrulama: `git status --short` çıktısında `services/storyboard-engine/target` veya `vendor` görünmemeli.

- [ ] **Step 5: Commit**

```bash
git add scripts/setup_piper.ps1 .gitignore
git commit -m "build(engine): add piper installation script for Turkish narration"
```

---

## Task 11: Python EngineClient ve StoryboardProvider

**Files:**
- Create: `agent_app/storyboard/client.py`, `agent_app/storyboard/provider.py`
- Modify: `agent_app/video_generation.py` (`PROVIDER_CLASSES` kaydı, `VideoProviderNotConfigured` tanımı)
- Modify: `emog_project/settings.py` (`VIDEO_GENERATION` → `storyboard` sağlayıcısı + motor ayarları)
- Test: `agent_app/tests_storyboard_engine.py`

**Interfaces:**
- Consumes: `agent_app/storyboard/schema.py::validate_storyboard`, Rust API sözleşmesi (Task 9)
- Produces:
  - `agent_app/storyboard/client.py`:
    - `class EngineError(RuntimeError)`
    - `class EngineUnavailable(EngineError)`
    - `class EngineClient: __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 30.0)` — `base_url` verilmezse `settings.VIDEO_GENERATION["storyboard_engine_url"]` (varsayılan `http://127.0.0.1:8787`), token `settings.VIDEO_GENERATION["storyboard_engine_token"]` (env `EMOG_STORYBOARD_ENGINE_TOKEN`)
    - `health(self) -> dict` — bağlantı hatası → `EngineUnavailable`
    - `voices(self) -> dict`
    - `render(self, storyboard: dict, *, fps: int = 24, width: int = 1920, height: int = 1080) -> str` — job_id döner
    - `status(self, job_id: str) -> dict`
    - `fetch_video(self, job_id: str, dest: Path) -> Path`
  - `agent_app/storyboard/provider.py`:
    - `class StoryboardProvider(VideoProvider): name = "storyboard"; display_name = "EMOG Storyboard"`
    - `available(self) -> bool` — `offline` modda False; `EngineClient().health()` başarılı ve `ffmpeg` varsa True (sağlık kontrolü 5 sn cache'lenir)
    - `generate(self, job) -> dict` — aşağıdaki result sözlüğünü döner
  - `agent_app/video_generation.py`:
    - `class VideoProviderNotConfigured(RuntimeError)`
    - `PROVIDER_CLASSES["storyboard"] = StoryboardProvider`
  - `emog_project/settings.py` → `VIDEO_GENERATION`:
    - `"storyboard_engine_url": os.environ.get("EMOG_STORYBOARD_ENGINE_URL", "http://127.0.0.1:8787")`
    - `"storyboard_engine_token": os.environ.get("EMOG_STORYBOARD_ENGINE_TOKEN", "")`
    - `"storyboard_timeout": int(os.environ.get("EMOG_STORYBOARD_TIMEOUT", "30"))`
    - `"providers"` / `"provider_order` default → `"storyboard,openai,stability,replicate,nvidia,local"`

**`StoryboardProvider.generate` akışı ve döndürdüğü `result`:**
1. `job.meta["storyboard"]` **önceden hazırlanmış** storyboard varsa onu kullan. Yoksa `VideoProviderNotConfigured("storyboard planı hazır değil")` yükselt — **planner bağlama Task 12'de eklenir** (Task 11 tek başına test edilebilir kalsın diye bilinçli olarak ertelenmiştir).
2. `client.health()` → başarısızsa **`EngineUnavailable` yakalanır ve `VideoProviderNotConfigured("storyboard motoru erişilebilir değil ...")` olarak yeniden yükseltilir** (istisna dönüşümü **sağlayıcı katmanındadır**; `_run_generation_impl` yalnızca `VideoProviderNotConfigured` tanır, `agent_app.storyboard.client` bağımlılığı kurmaz).
3. `client.render(storyboard, fps=job.fps or 24, width=job.width, height=job.height)` → job_id; 2 sn aralıkla `client.status()` polling (maksimum 900 sn); `failed` → `RuntimeError(engine error)`.
4. `client.fetch_video(job_id, media_root/"videos"/f"{job.id}.mp4")`.
5. Dönen sözlük: `{"provider": "storyboard", "output": "<abs yol>", "relative_output": "videos/<job.id>.mp4", "renderer": "storyboard-2d", "fps": 24, "frames": N, "duration": D, "audio": {"engine": "piper|sapi|none", "enabled": true}, "storyboard": {...}, "engine_job_id": "...", "plan": {...}}`

**Import biçimi (sözleşme):** `provider.py` istemciyi `from agent_app.storyboard.client import EngineClient` biçiminde **modül seviyesinde** adla içe aktarır; testler `patch("agent_app.storyboard.provider.EngineClient.health", ...)` ile değiştireceği için bu yazım zorunludur. `StoryboardProvider.available()` **bağlantı hatasında istisna fırlatmaz**, `False` döner (motor kapalıyken sağlayıcı seçimi sessizce devam etmelidir).

- [ ] **Step 1: Failing test yaz** — `agent_app/tests_storyboard_engine.py`:

```python
class EngineClientTests(SimpleTestCase):
    def test_health_raises_engine_unavailable(self):
        with patch("agent_app.storyboard.client.requests.Session.get", side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(EngineUnavailable):
                EngineClient(base_url="http://127.0.0.1:1").health()

class StoryboardProviderTests(TestCase):
    def test_generate_returns_renderer_and_storyboard(self):
        # EngineClient mock: health→{"ok":True}, render→"job1", status→completed+manifest, fetch_video→Path
        job = VideoJob.objects.create(user=self.user, prompt="bakkal filmi", duration=5, width=320, height=240, fps=24)
        result = StoryboardProvider(vg._cfg()).generate(job)
        self.assertEqual(result["renderer"], "storyboard-2d")
        self.assertEqual(result["audio"]["engine"], "piper")

    def test_generate_fails_when_engine_unavailable(self):
        # health → EngineUnavailable → provider VideoProviderNotConfigured yükseltir
        with self.assertRaises(VideoProviderNotConfigured):
            StoryboardProvider(vg._cfg()).generate(job)
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_storyboard_engine.EngineClientTests agent_app.tests_storyboard_engine.StoryboardProviderTests -v 2`
Expected: FAIL — modüller yok.

- [ ] **Step 3: Uygula** — `client.py`: `requests.Session` + `X-Engine-Token` header; `render` gövdesi `{"storyboard": ..., "fps": ..., "width": ..., "height": ...}`; hata durumları `EngineError` alt sınıflarına çevrilir. `provider.py`: `VideoProvider` arayüzü (`generate`, `edit`, `available`) — `edit` mevcut `LocalProvider.edit` davranışını korur. `video_generation.py`: `VideoProviderNotConfigured` tanımı + `PROVIDER_CLASSES` kaydı. `settings.py`: yukarıdaki anahtarlar.

- [ ] **Step 4: Testin geçtiğini doğrula** — aynı komut → PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/storyboard agent_app/video_generation.py emog_project/settings.py agent_app/tests_storyboard_engine.py
git commit -m "feat(video): storyboard provider talking to the Rust engine"
```

---

## Task 12: Python planner (LLM + araştırma + kullanıcı senaryosu + fallback)

**Files:**
- Create: `agent_app/storyboard/prompts.py`, `agent_app/storyboard/planner.py`
- Modify: `agent_app/storyboard/provider.py` (planner'ı kullanacak şekilde)
- Test: `agent_app/tests_storyboard_engine.py`

**Interfaces:**
- Consumes: `agent_app.storyboard.schema.validate_storyboard`, `agent_app.views.llm_create_resilient`, `agent_app.buildkit.search.search`
- Produces:
  - `agent_app/storyboard/planner.py`:
    - `def plan_storyboard(*, prompt: str, duration: int, user_script: str | None = None, research: bool = False, style: str = "cinematic-2d", language: str = "tr") -> tuple[dict, dict]`
      - Dönen `meta`: `{"source": "user_script" | "llm" | "llm_fallback", "model": "<model id>"|None, "research": [{"title","url"}...], "notes": "..."}`
    - `def structure_user_script(script: str, *, duration: int, style: str, language: str) -> dict` — **LLM çağırmadan** metni sahne/beat'lere böler
    - `def fallback_storyboard(prompt: str, *, duration: int, style: str, language: str) -> dict` — **LLM çağırmadan** deterministik senaryo
  - `agent_app/storyboard/prompts.py`:
    - `SYSTEM_PROMPT: str` — "Sen bir senaryo yazarsın. Yalnızca JSON döndür..." + kapalı şema alan listesi
    - `def build_user_prompt(prompt: str, *, duration: int, style: str, language: str, research: list[dict]) -> str`
  - **Task 12 ayrıca `agent_app/storyboard/provider.py`'yi bağlar**: `StoryboardProvider.generate` artık `job.meta["storyboard"]` yoksa `plan_storyboard(prompt=job.prompt, duration=job.duration, user_script=job.meta.get("storyboard_script"), research=bool(job.meta.get("research")), style=job.meta.get("style") or "cinematic-2d")` çağırır ve dönen `meta`'yı sonuç sözlüğünün `plan` alanına yazar. `job.meta["storyboard"]` önceden hazırsa **planner hiç çağrılmaz** (birebir aynı senaryo yeniden kullanılır).

**Kurallar:**
- `user_script` verilirse: JSON ise doğrudan `validate_storyboard` → kaynak `user_script`; değilse `structure_user_script` → kaynak `user_script`. **Hiçbir durumda LLM çağrısı yapılmaz.**
- `user_script` yoksa: `research=True` ise `search.search(prompt, count=5)` çağrılır (hata → boş liste, akış devam eder); LLM'e JSON istenir; yanıt JSON'u çıkarılır (kod bloğu temizleme + ilk `{...}` kesiti), `validate_storyboard` uygulanır. Geçerliyse kaynak `llm`. Geçersiz/hata ise `fallback_storyboard` → kaynak `llm_fallback`.
- `structure_user_script`: metni boş satırlara ve cümlelere böler; `Ad: replik` kalıbı → `dialogue` beat (speaker = Ad), diğerleri `narration`; süreler karakter sayısına orantılı dağıtılır, toplam ≈ `duration`; sahneler varsayılan 3'e bölünür (en az 1).
- `fallback_storyboard`: prompt cümleleri → beat'ler; saat tahmini anahtar kelimelerle (`gece`→`night`, `sabah`→`dawn`, `akşam`→`dusk`, `gündüz`→`day`), palet ve arka plan `kind` anahtar kelimelerle (`bakkal`/`shop`→`shop`, `sokak`→`street`, `şehir`→`city`, `orman`/`doğa`→`nature`, aksi → `abstract`).

- [ ] **Step 1: Failing test yaz**

```python
class PlannerTests(SimpleTestCase):
    def test_user_script_bypasses_llm(self):
        with patch("agent_app.views.llm_create_resilient", side_effect=AssertionError("LLM çağrılmamalı")):
            sb, meta = plan_storyboard(prompt="x", duration=10, user_script="Ali: Merhaba.\nDışarıda yağmur yağıyor.")
        self.assertEqual(meta["source"], "user_script")
        self.assertTrue(sb["scenes"])
        self.assertEqual(sb["scenes"][0]["beats"][0]["kind"], "dialogue")

    def test_user_script_json_is_used_as_is(self):
        data = json.loads((FIXTURE_DIR / "storyboard_valid.json").read_text(encoding="utf-8"))
        sb, meta = plan_storyboard(prompt="x", duration=10, user_script=json.dumps(data))
        self.assertEqual(meta["source"], "user_script")
        self.assertEqual(sb["title"], data["title"])

    def test_llm_plan_is_validated(self):
        # llm_create_resilient mock geçerli storyboard döner → meta["source"] == "llm"

    def test_invalid_llm_output_falls_back(self):
        # mock "not json" döner → meta["source"] == "llm_fallback", storyboard geçerli

    def test_research_is_off_by_default(self):
        with patch("agent_app.buildkit.search.search", side_effect=AssertionError("arama yapılmamalı")):
            plan_storyboard(prompt="x", duration=10, user_script=None, research=False)

    def test_research_flag_calls_search(self):
        with patch("agent_app.buildkit.search.search", return_value=FakeSearchResponse([...])) as s:
            plan_storyboard(prompt="x", duration=10, research=True)
        self.assertTrue(s.called)
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `manage.py test agent_app.tests_storyboard_engine.PlannerTests -v 2` → FAIL.

- [ ] **Step 3: Uygula** — `prompts.py` ve `planner.py` yukarıdaki kurallarla. LLM çağrısı `agent_app.views.llm_create_resilient(model=settings.NVIDIA_TASK_MODELS["default"], messages=[{"role":"system","content":SYSTEM_PROMPT},{"role":"user","content":user_prompt}], temperature=0.4, max_tokens=3000)` ile; `response.choices[0].message.content` alınır.

- [ ] **Step 4: Testin geçtiğini doğrula** → PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/storyboard agent_app/tests_storyboard_engine.py
git commit -m "feat(film): storyboard planner with llm, research and script passthrough"
```

---

## Task 13: Dürüstlük, endpoint, Studio ve chat entegrasyonu

**Files:**
- Modify: `agent_app/video_generation.py` (`_run_generation_impl`, `NvidiaProvider.generate`, `LocalProvider.generate`, `_select_provider_name`)
- Modify: `agent_app/video_views.py` (`video_generate`)
- Modify: `agent_app/chat_media.py` (video dalı mesajı)
- Modify: `agent_app/templates/agent_app/studio.html` (`#media-video-form` + `submitVideoGenerate`)
- Test: `agent_app/tests_storyboard_engine.py`

**Interfaces:**
- Consumes: Task 11 `StoryboardProvider`, Task 12 `plan_storyboard`
- Produces:
  - `video_generation.py`:
    - `NvidiaProvider.generate` → `raise VideoProviderNotConfigured("NVIDIA gerçek video üretimi bu ortamda yapılandırılmadı")`
    - `LocalProvider.generate` → sonuç sözlüğüne `"renderer": "placeholder-slideshow"` ve `"notice": "Yalnızca renk ve metin içeren geçici önizleme."` eklenir
    - `_run_generation_impl` yeni dallanma:
      - `VideoProviderNotConfigured` → job `failed`, `job.error = str(exc)`, `job.meta` += `{"not_configured": True, "provider_requested": prov_name, "renderer": None}`; **local'e düşülmez**
      - `EngineUnavailable` → `VideoProviderNotConfigured("storyboard motoru erişilebilir değil ...")` olarak sarmalanır → aynı yol
      - diğer `Exception` → local placeholder'a düşülür, `job.meta` += `{"fallback_from": prov_name, "fallback_reason": f"{type(exc).__name__}: {exc}", "renderer": "placeholder-slideshow"}`
      - başarı → `job.meta` += `{"renderer": result.get("renderer"), "audio": result.get("audio"), "storyboard": result.get("storyboard"), "plan": result.get("plan"), "engine_job_id": result.get("engine_job_id"), "fps": result.get("fps"), "frames": result.get("frames")}`
    - `_local_generate` fps düzeltmesi: `fps = max(1, 300 // duration)` yerine `fps = min(fps, max(12, max_frames // duration))`, `max_frames = 3600` (300 sn × 12 fps = 3600); `job.fps` güncel değerle yazılır
    - `_select_provider_name`: `offline` → `"local"` (mevcut test korunur); hiçbir sağlayıcı yoksa `"local"` yerine `""` döner ve `_run_generation_impl` bu durumda `not_configured` ile `failed` yapar
  - `video_views.py::video_generate` yeni gövde alanları:
    - `storyboard_script` (str), `research` (bool), `tts` (bool), `voice` (str|None), `style` (str) → `kwargs` → `job.meta`
    - `job` yanıtına `renderer` ve `audio` alanları eklenir
  - `studio.html` form alanları: `media-video-script` (textarea, name=`storyboard_script`), `media-video-research` (checkbox, name=`research`), `media-video-tts` (checkbox, name=`tts`, checked), `media-video-style` (select: `cinematic-2d`, `flat`)
  - `chat_media.py`: video dalında `completed` mesajı "Storyboard videosu üretildi (…)" / "Geçici önizleme (yalnızca renk+metin)" ayrımı yapar

- [ ] **Step 1: Failing test yaz** — `agent_app/tests_storyboard_engine.py`:

```python
class VideoHonestyTests(TestCase):
    def test_nvidia_provider_raises_not_configured(self):
        job = VideoJob.objects.create(user=self.user, prompt="x")
        with self.assertRaises(VideoProviderNotConfigured):
            NvidiaProvider(vg._cfg()).generate(job)

    def test_local_result_is_labeled_placeholder(self):
        job = vg._generate_video_impl(prompt="x", user=self.user, duration=5, resolution=(160,120), provider="local")
        vg._run_generation_impl(str(job.id)); job.refresh_from_db()
        self.assertEqual(job.result["renderer"], "placeholder-slideshow")
        self.assertEqual(job.meta["renderer"], "placeholder-slideshow")

    def test_provider_failure_records_fallback_meta(self):
        # openai sağlayıcısı RuntimeError fırlatsın → meta["fallback_from"] == "openai"

    def test_not_configured_job_fails_without_local_fallback(self):
        # provider'ı AÇIKÇA "nvidia" ver (otomatik seçim test ortamında openai'ye düşer)
        job = vg._generate_video_impl(prompt="x", user=self.user, duration=5, resolution=(160,120), provider="nvidia")
        vg._run_generation_impl(str(job.id)); job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertTrue(job.meta.get("not_configured"))
        self.assertEqual(job.output_path, "")

    def test_storyboard_provider_is_preferred_when_engine_is_healthy(self):
        with patch("agent_app.storyboard.provider.EngineClient.health", return_value={"ok": True}):
            self.assertEqual(vg._select_provider_name({**vg._cfg(), "provider_order": ["storyboard", "nvidia", "local"]}), "storyboard")

    def test_long_duration_keeps_reasonable_fps(self):
        # 180 sn istek → fps 1'e düşmez (>= 12), kare sayısı makul kalır
        job = vg._generate_video_impl(prompt="x", user=self.user, duration=180, resolution=(160,120), provider="local")
        vg._run_generation_impl(str(job.id)); job.refresh_from_db()
        self.assertGreaterEqual(job.fps, 12)
        self.assertLessEqual(job.fps * job.duration, 3600)

class VideoEndpointTests(TestCase):
    def test_generate_accepts_storyboard_script(self):
        # POST /api/video/generate/ {"prompt":"x","storyboard_script":"Ali: Merhaba"} → job.meta["storyboard_script"] == "Ali: Merhaba"

    def test_generate_requires_auth(self):
        # anonim → 401

    def test_job_detail_exposes_renderer(self):
        # kendi job'unun detayında meta.renderer görünür; başkasının job'u → 404
```

- [ ] **Step 2: Testin başarısız olduğunu doğrula** — `manage.py test agent_app.tests_storyboard_engine.VideoHonestyTests agent_app.tests_storyboard_engine.VideoEndpointTests -v 2` → FAIL.

- [ ] **Step 3: Uygula** — yukarıdaki Interfaces maddeleri birebir. `video_views.py` içinde `research`/`tts` değerleri JSON body'den `"true"/True/1` gibi değerleri de kabul etmeli (form `FormData` "on" gönderir → `"on"` → True olarak yorumlanmalı). `studio.html`'de `submitVideoGenerate` zaten tüm formu `FormData` ile gönderiyor → yeni alanlar otomatik gider; durum metni `showVideoResult` içinde `job.renderer`/`job.audio.engine` gösterilecek şekilde güncellenir.

- [ ] **Step 4: Testin geçtiğini doğrula** → PASS.

- [ ] **Step 5: Regresyon kontrolü**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_video_generation agent_app.tests_video_job agent_app.tests_storyboard_engine -v 1`
Expected: PASS (mevcut video testleri dahil).

- [ ] **Step 6: Commit**

```bash
git add agent_app/video_generation.py agent_app/video_views.py agent_app/chat_media.py agent_app/templates/agent_app/studio.html agent_app/tests_storyboard_engine.py
git commit -m "feat(video): honest storyboard generation wired into studio and chat"
```

---

## Task 14: Uçtan uca doğrulama, dokümantasyon ve tam suite

**Files:**
- Create: `docs/superpowers/specs/2026-12-08-emog-storyboard-engine-design.md` içine "Uygulama notları" bölümü (motor başlatma komutu, env değişkenleri)
- Create: `services/storyboard-engine/README.md` (derleme, çalıştırma, API özeti)
- Modify: `.env.example` (`EMOG_STORYBOARD_*` değişkenleri)

**Interfaces:**
- Consumes: Task 1-13'ün tamamı
- Produces: çalışan uçtan uca akış + doğrulanmış kanıt

- [ ] **Step 1: Motoru derle**

Run: `cargo build --release --manifest-path services/storyboard-engine/Cargo.toml`
Expected: `services/storyboard-engine/target/release/storyboard-engine.exe` oluşur.

- [ ] **Step 2: Motoru başlat ve sağlık kontrolü yap**

Run (arka planda): `& 'services/storyboard-engine/target/release/storyboard-engine.exe'`
Expected log: `listening on 127.0.0.1:8787`.
Run: `Invoke-RestMethod http://127.0.0.1:8787/v1/health | ConvertTo-Json`
Expected: `ok=true`, `renderer="storyboard-2d"`, `ffmpeg=true`, `tts` içinde `piper` (Piper kurulduysa).

- [ ] **Step 3: Django üzerinden gerçek video üret**

Worktree'de `db.sqlite3` **gitignore'lıdır** ve canlı geliştirme veritabanıyla paylaşılmaz; bu yüzden worktree'ye **kendi** veritabanını kur: `manage.py migrate --noinput` (yeni, boş `db.sqlite3`), ardından `manage.py shell` ile bir kullanıcı oluştur. Sonra `vg._generate_video_impl(prompt='bir bakkalcinin filmini yap', user=<kullanıcı>, duration=12, resolution=(1280,720), provider='storyboard')` + `vg._run_generation_impl(...)`.
Expected: job `completed`, `job.meta["renderer"] == "storyboard-2d"`, `job.meta["audio"]["engine"]` (`piper`), `media/videos/<id>.mp4` dosyası var.

- [ ] **Step 4: Çıktıyı görsel olarak doğrula**

Run: ffmpeg ile 0. kare PNG'ye çıkar (`ffmpeg -i out.mp4 -frames:v 1 frame0.png`), sonra `frame0.png` dosyasını `read` aracıyla aç ve **pembe tek renk olmadığını**, sahne katmanlarının ve altyazının bulunduğunu doğrula.
Expected: farklı renkler, karakter/şehir siluetleri, alt bantta Türkçe metin.

- [ ] **Step 5: Ses akışını doğrula**

Run: `ffmpeg -i out.mp4 -f null -` stderr çıktısında `Stream #0:1: Audio: aac` görünür (TTS varsa) ve süre `Duration` satırı video ile uyumlu.
Expected: ses akışı mevcut; `none` motoru kullanıldıysa yalnızca video akışı.

- [ ] **Step 6: Motor kapalıyken hata yolunu doğrula**

Motoru durdur; aynı üretimi tekrarla → job `failed`, `job.error` "storyboard motoru erişilebilir değil" içerir, `job.meta["not_configured"] is True`, `job.output_path == ""`.
Expected: **pembe ekran üretilmez.**

- [ ] **Step 7: Tam Django suite**

Run: `& '.venv\Scripts\python.exe' manage.py test agent_app -v 1`
Expected: yalnızca **6 baseline hatası** (Global Constraints'te listelenen) kalan; yeni hata yok.

- [ ] **Step 8: Rust suite**

Run: `cargo test --manifest-path services/storyboard-engine/Cargo.toml`
Expected: tüm testler PASS.

- [ ] **Step 9: Dokümantasyon**

`README.md` (motor): derleme/çalıştırma, `/v1/*` uçları, env değişkenleri, Piper kurulumu. `.env.example`: `EMOG_STORYBOARD_ENGINE_URL`, `EMOG_STORYBOARD_ENGINE_TOKEN`, `EMOG_STORYBOARD_FFMPEG`, `EMOG_STORYBOARD_BIND`, `EMOG_STORYBOARD_MAX_DURATION`. Tasarım dokümanına "Uygulama notları" (motor başlatma komutu + örnek curl) ekle.

- [ ] **Step 10: Commit**

```bash
git add services/storyboard-engine/README.md .env.example docs/superpowers/specs/2026-12-08-emog-storyboard-engine-design.md
git commit -m "docs(engine): storyboard engine usage and end-to-end verification"
```

---

## Execution Notes

- **Test komutları (Windows PowerShell):**
  - Rust: `cargo test --manifest-path services/storyboard-engine/Cargo.toml`
  - Python: `& '.venv\Scripts\python.exe' manage.py test agent_app.tests_storyboard_engine -v 2`
  - Python env: `PYTHONIOENCODING=utf-8`, `SECRET_KEY=test-secret-key`, `EMOG_JWT_SECRET=test-jwt-secret`, `DEBUG=true`, `NVIDIA_API_KEY=nvapi-test-local`, `OPENAI_API_KEY=sk-test-local`
- **Süreç disiplini:** Rust motoru geliştirme sırasında tek bir foreground süreç olarak çalıştırılır; görev bitince kapatılır. SAPI geri çağırması dışında PowerShell spawn edilmez.
- **Git:** `main` üzerinden `feat/storyboard-engine` branch'i açılır; her görev ayrı commit. Merge kararı uygulama sonunda kullanıcıya sunulur (bu projede geçmiş tercih: "Merge back to main locally").
- **Veritabanı:** `db.sqlite3` ve WAL dosyalarına dokunulmaz; migration yok (mevcut `VideoJob` alanları yeterli).
