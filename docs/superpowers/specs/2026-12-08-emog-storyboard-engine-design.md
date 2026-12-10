# EMOG Storyboard Engine — Rust Tabanlı Video Üretim Servisi

**Tarih:** 2026-12-08
**Durum:** Taslak — onay bekliyor
**Kapsam:** Dilim 1 (2D storyboard + TTS + altyazı), Dilim 2 (3D) tasarımı

---

## 1. Problem ve kanıtlanmış kök neden

"Video oluştur" isteği pembe bir ekran üretiyor; ekranda prompt yazıyor, ne senaryo ne grafik var.

Kanıtlanmış kök neden (üretim logları, DB kayıtları ve çıkarılan kare ile doğrulandı):

1. `agent_app/video_generation.py::_make_frame` (575-603) düz renkli `Image.new("RGB", ...)` + prompt alt yazısı + beyaz ilerleme çubuğu çiziyor. Rengin kaynağı `_color_for_prompt` → prompt'un MD5 hash'i. Kullanıcının prompt'u tam olarak pembeye düşüyor.
2. `NvidiaProvider.generate` (385-387) bilerek yerel slideshow'a devrediyor:
   `return LocalProvider(self.config).generate(job)`. Yani `job.provider == "nvidia"` iken `job.result["provider"] == "local"`.
3. Bu **sessiz sahte başarı**: `status=completed`, `error=""`, `job.meta={}`. Görsel yolunda aynı durum `meta.fallback_from` / `meta.fallback_reason` ile işaretleniyor (`image_generation.py:644-651`), video yolunda **yazılmıyor** (`_run_generation_impl:1253-1267`). Bu, Film World branch'inin "sahte başarı yok; provider yoksa net `failed/not_configured`" kuralının ihlalidir.
4. Kare bütçesi: `_local_generate:629-633` → `n_frames = duration * fps`; 300 kare sınırı aşılınca `fps = max(1, 300 // duration)` → 180 sn videoda **1 fps** (180 kare). `rawvideo / not enough frames to estimate rate` uyarısı zararsızdır (birebir repro edildi, dosya geçerli çıktı); sebebi eski `imageio` yazıcısının `-r`'yi çıktı tarafına koymasıdır.
5. Erişilebilir gerçek video üreticisi yok: NVIDIA kataloğunda 32 model var, hiçbiri video üretim modeli değil; `cosmos3-nano` ve tüm görsel uçları **404**; `OPENAI_API_KEY` boş. Yani bugün "yapay zekâ videosu" üretmek mümkün değil.

Ek kök neden (bu araştırmada bulundu, ön koşul):

6. **Uygulamanın LLM yolu kırık.** `.env` varsayılanı `nvidia/nemotron-3-super-120b-a12b` → **HTTP 410 (Gone)**. `_is_model_unavailable` (`views.py:781-789`) yalnızca 404/"not found for account"/"model_not_found"/"does not exist" arıyor; 410'ı yakalamadığı için `llm_create_resilient` yedek modele de düşmüyor ve çağrı doğrudan patlıyor. Doğrulanmış çalışan modeller: `nvidia/nemotron-3-ultra-550b-a55b` (HTTP 200), `nvidia/nemotron-3.5-bolt-e4b` (HTTP 200).

Bu kusur Film World branch'inden **değil**; branch öncesinden gelen pre-existing bir kusurdur (`git diff b61f1c46..49ed28da -- agent_app/video_generation.py agent_app/image_generation.py` → boş).

---

## 2. Hedef

"Video oluştur" isteği:

- Prompt (veya kullanıcının kendi senaryosu) → **gerçek içerikli, çok sahneli bir video**.
- Görüntü **bizim kodumuzla** üretilir (LLM piksel üretmez).
- **TTS seslendirme + altyazı** birlikte.
- Durum **dürüst**: motor yoksa `failed`/`not_configured`; üretilen şey "storyboard videosu" olarak etiketlenir, "AI fotoreal video" diye pazarlanmaz.

Kullanıcı kararı (2026-12-08): **ayrı bir uygulama** (Rust), EMOG Studio içinden kullanılacak; **önce 2D, sonra 3D**; senaryo ya modelin yazdığı ya da kullanıcının verdiği; **TTS + altyazı**.

---

## 3. Mimari

```
Studio → Media → "Video üret" formu (veya chat "video oluştur")
        │
        ▼
Django: POST /api/video/generate/          (mevcut endpoint, genişletilir)
        │  VideoJob oluştur (durum: queued)
        ▼
agent_app/storyboard/planner.py            (beyin — Python, mevcut LLM istemcisi)
        ├─ kullanıcı senaryo verdiyse → planner ATLANIR (LLM çağrısı yok)
        ├─ "araştır/hikaye yaz" istenirse → web araştırması (buildkit/search.py)
        └─ LLM → katı JSON storyboard (senaryo)
        ▼
agent_app/storyboard/provider.py           (köprü)
        │  HTTP POST /v1/render  (storyboard JSON + ses seçenekleri)
        ▼
┌─────────────────────────────────────────────────────────┐
│ storyboard-engine  (Rust, ayrı uygulama)                │
│   axum HTTP servisi                                    │
│   ├─ /v1/health                                         │
│   ├─ /v1/render          → { job_id }                    │
│   ├─ /v1/render/{id}     → { status, progress, ... }     │
│   ├─ /v1/render/{id}/video → mp4 (octet-stream)         │
│   └─ /v1/voices         → kullanılabilir TTS sesleri     │
│   İç: tiny-skia kare üretimi → ffmpeg → mp4              │
│        TTS (sapi/piper/espeak/none) → wav → ffmpeg mux   │
└─────────────────────────────────────────────────────────┘
        │
        ▼
Django: mp4'ü media/videos/{job_id}.mp4'e yazar, VideoJob güncellenir
        Studio/chat: video hazır → dürüst mesaj + meta
```

**Sorumluluk paylaşımı (bilinçli seçim):**

- **Rust motor = saf renderer.** LLM, web araması, iş mantığı Django'da kalır → tek LLM istemcisi, tek anahtar yönetimi, test edilebilir Python tarafı.
- **Django = beyin + orkestratör.** Mevcut `VideoJob` tablosu, mevcut provider mimarisi, mevcut Studio/chat yolları bozulmadan korunur.
- Motor, **storyboard JSON'u** alıp video üretir. Aynı JSON, hem 2D hem 3D mod için sözleşmedir → Faz 2'de Django tarafı değişmeden 3D çıktı eklenir.

### Rust projesinin yeri

`emog/services/storyboard-engine/` (self-contained Cargo projesi, EMOG reposu içinde, bağımsız çalıştırılabilir). Alternatif: ayrı repo. Repo içinde tutmanın avantajı: sürüm kontrolü, CI, tek `git clone` ile kurulum. Django bunu `EMOG_STORYBOARD_ENGINE_URL` ile adresler; motor ayrı süreç olarak çalışır (`cargo run` / `cargo build --release` + exe).

---

## 4. Storyboard sözleşmesi (kapalı şema)

Tek kaynak: `agent_app/storyboard/schema.py` (Python) ve Rust tarafında `serde` `deny_unknown_fields` ile aynı şema. Sözleşme sürümlenir (`version: 1`); uyumsuz sürüm reddedilir.

```jsonc
{
  "version": 1,
  "title": "Bakkalın Sabahı",
  "logline": "Bir bakkalın gün doğumundan gün batımına kadarki hikâyesi.",
  "language": "tr",
  "style": "cinematic-2d",
  "characters": [
    { "id": "c1", "name": "Ali", "silhouette": "adult", "palette": "#2f3e46" }
  ],
  "scenes": [
    {
      "id": "s1",
      "location": "Mahalle bakkalı",
      "time": "dawn",              // day|dawn|dusk|night|interior
      "mood": "dingin",
      "shot": "establishing",      // establishing|wide|medium|close|over-shoulder
      "duration": 6.0,             // 1..30 sn, toplam <= istenen süre
      "background": { "kind": "shop", "palette": ["#f2c14e", "#3d405b"] },
      "camera": { "move": "pan_right", "intensity": 0.3 },
      "beats": [
        { "kind": "action",     "speaker": null, "text": "Ali vitrinin tozunu siler.", "duration": 3.0 },
        { "kind": "dialogue",   "speaker": "Ali", "text": "Günaydın.", "duration": 2.0 },
        { "kind": "narration",  "speaker": null, "text": "Mahalle uyanır.", "duration": 1.0 },
        { "kind": "title",      "speaker": null, "text": "SAHNE 1", "duration": 1.5 }
      ]
    }
  ],
  "audio": { "tts": true, "voice": null, "rate": 1.0, "music": false }
}
```

Kurallar: `scenes` boş olamaz; `beats` metinleri boş olamaz; süreler toplamı istenen süreyi aşamaz (LLM aşarsa kırpılır ve kaydedilir); `additionalProperties: false` — bilinmeyen alan reddedilir.

---

## 5. Rust motorunun iç yapısı

**Crate:** `storyboard-engine` (Rust 2021, MSVC).

| Amaç | Crate | Gerekçe |
|---|---|---|
| HTTP sunucu | `axum` + `tokio` | async, düşük bağımlılık, stabil API |
| JSON | `serde`, `serde_json` | `deny_unknown_fields` ile kapalı şema |
| 2D raster | `tiny-skia` | CPU rasterizer; GPU/WebGL/başka yazılım gerekmez, Windows'ta sorunsuz |
| Font | `ab_glyph` + `fontdue` | TrueType raster; Türkçe karakter desteği |
| PNG | `image` | Kareleri PNG olarak ffmpeg'e boru hattı (rawvideo yerine PNG demux daha güvenli) |
| Hata | `anyhow`, `thiserror` | Uygulama hataları vs. sınır hataları |
| Log | `tracing` | Yapılandırılmış log |

**Render hattı:**

1. `Storyboard` parse + doğrula (kapalı şema, süre/aralık kontrolleri).
2. Sahne planı: her sahne için kare zaman çizelgesi (beat süreleri → kare aralıkları), kamera hareketi (statik/pan/zoom), geçişler (fade/cut/wipe) için zamanlama.
3. Kare üretimi (`tiny-skia`): dikey katmanlar — gökyüzü/ışık gradyanı (saat ve mood'a göre palet) → uzak siluet katmanı (şehir/bakkal/dağ) → yakın katman (zemin, tezgah, tabela) → karakter siluetleri (palet + boy) → kamera dönüşümü (pan/zoom) → başlık/diyalog altyazıları → alt yazı bandı.
4. Yazma: kareler PNG olarak geçici diske yazılır → `ffmpeg -framerate 24 -i frames/%06d.png ... out.mp4` (H.264, yuv420p, `-movflags +faststart`).
5. Ses: `beats` metinleri (dialogue/narration) TTS ile WAV'a çevrilir, zaman çizelgesine göre sessizlikle birleştirilir → `ffmpeg -i video.mp4 -i audio.wav -c:a aac -shortest out.mp4`.
6. Sonuç: `mp4` + `manifest.json` (kullanılan ses motoru, fps, kare sayısı, süre, seslendirilen metinler).

**ffmpeg:** sistem ffmpeg yok; `imageio-ffmpeg`'in paketlediği binary kullanılacak
(`C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe`, v9.0.2).
Motor `EMOG_STORYBOARD_FFMPEG` ile bunu (veya PATH'teki ffmpeg'i) kullanır; yoksa **net hata** verir (sahte dosya yazmaz).

**TTS (çoklu arka uç, dürüst raporlama):**

| Arka uç | Durum | Not |
|---|---|---|
| `piper` | Faz 1'de kurulacak | **Varsayılan.** `piper.exe` + `tr_TR-fairvox-medium` modeli; Türkçe doğal ses. Tek seferlik indirme (onaylandı). Motor modeli CLI olarak çağırır (stdin → WAV). |
| `sapi` | Windows'ta hazır | COM `ISpVoice`; bu makinede tek ses **Microsoft Zira (en-US)** → Türkçe metni İngilizce telaffuz eder. Piper kurulu değilse otomatik yedek. |
| `espeak-ng` | Kurulu değil | Hafif, robotik; kurulum gerekir. |
| `none` | Her zaman | Ses yok; **altyazılar yine de üretilir**. |

Motor `GET /v1/voices` ile hangi arka uçların kullanılabilir olduğunu döner; Django bunu job meta'sına yazar (`audio.engine`), sonuç metninde belirtir. Altyazı her zaman üretilir (TTS olsa da olmasa da) → TTS kalitesi düşük olsa da video anlaşılır.

**Yapılandırma (env):**

```
EMOG_STORYBOARD_ENGINE_URL=http://127.0.0.1:8787      # Django -> motor
EMOG_STORYBOARD_ENGINE_TOKEN=...                      # paylaşılan sır (Django->motor)
EMOG_STORYBOARD_BIND=127.0.0.1:8787
EMOG_STORYBOARD_FFMPEG=<yol veya PATH>
EMOG_STORYBOARD_FONT=<ttf yolu> (boşsa sistem fontları taranır)
EMOG_STORYBOARD_TTS=sapi|none
EMOG_STORYBOARD_MAX_DURATION=300
```

**Güvenlik:** motor yalnızca yerel adrese bind olur; istek başlığında token doğrulanır; girdi JSON'u diske yol olarak yazılmaz (dosya adı yalnızca motorun ürettiği `job_id`); maksimum süre/kare/boyut sınırları; gelen isteklerden hiçbir komut çalıştırılmaz (ffmpeg argümanları sabit şablonla üretilir, kullanıcı metni yalnızca `-i` girdisi/filtresi içinde güvenli biçimde kaçırılır).

---

## 6. Django tarafı

### 6.1 Yeni paket: `agent_app/storyboard/`

| Dosya | Sorumluluk |
|---|---|
| `schema.py` | Storyboard şeması + katı doğrulama (bilinmeyen alan/bad type reddi) |
| `planner.py` | Kullanıcı senaryosu varsa bypass; yoksa LLM planı; "araştır" istenirse web araştırması |
| `prompts.py` | Senaryo yazma promptu (Türkçe, katı JSON, kapalı şema) |
| `provider.py` | Rust motora HTTP istemci (health, render, poll, video çekme) |
| `client.py` | Timeout'lu, retry'li, hata sınıflı HTTP istemcisi |

### 6.2 `video_generation.py` değişiklikleri

- Yeni provider: `StoryboardProvider` — `available()` = motor `health` yanıtı veriyorsa + ffmpeg var.
- Provider önceliği: `storyboard` → `openai`/`stability`/`replicate`/`nvidia` (gerçek video üretimi olanlar) → `local` (yalnızca açıkça "placeholder" olarak).
- **`nvidia` video provider artık sessizce yerel slideshow'a devretmez**: gerçek video üretimi yapılandırılmadığında `not_configured` fırlatır → job `failed`, `error` dolu, `meta.not_configured=True`.
- **`local` provider** (pembe slideshow) korunur ama dürüstleştirilir: `meta.fallback_from`, `meta.fallback_reason`, `meta.renderer="placeholder-slideshow"` yazılır ve kullanıcıya "geçici önizleme (yalnızca renk+metin)" denir. Öncelikle `storyboard` varken hiç seçilmez.
- `_run_generation_impl` artık **her** sağlayıcı geçişini `meta`'ya yazar (görsel yolundaki gibi).
- Kare bütçesi düzeltmesi: yeni `storyboard` sağlayıcısı 24 fps + `max_frames` bütçesi kullanır (örn. 180 sn → 12 fps, 2160 kare); `local` placeholder için de 300 kare sınırı yerine süreye bağlı makul fps (1 fps'e düşme kaldırılır).

### 6.3 Uç noktalar

- `POST /api/video/generate/` (mevcut) — yeni isteğe bağlı alanlar:
  - `storyboard_script` (kullanıcının senaryosu, metin): verilirse **LLM'e gidilmez**, doğrudan storyboard JSON'una dönüştürülür.
  - `research` (bool): "araştır" → web araması yapılır, sonuçlar senaryoya bağlam olarak girer.
  - `voice` / `tts` (bool): seslendirme tercihi.
  - `style`: `cinematic-2d` (varsayılan), `flat` (minimum çizim).
- `GET /api/video/jobs/{id}/` — mevcut job detayı + `meta` (storyboard, ses motoru, araştırma kaynakları).
- Chat yolu (`chat_media.py`): "video oluştur ..." → aynı `storyboard` sağlayıcısını kullanır; cevap metni üretimin türünü dürüstçe belirtir.

### 6.4 LLM sağlığı (ön koşul, ayrı küçük düzeltme)

- `_is_model_unavailable` → **HTTP 410**'ı da "model kullanılamaz" sayar.
- Varsayılan model → doğrulanmış çalışan `nvidia/nemotron-3-ultra-550b-a55b` (yedek: `nvidia/nemotron-3.5-bolt-e4b`).
- `.env` örnek dosyası (`emog_project/.env.example` veya kök `.env.example`) güncellenir.
- Test: 410 model → yedek modele düşüş; 404 → düşüş; ikisi de yoksa net hata.

### 6.5 Studio arayüzü (mevcut `#media-video-form`)

- Yeni alanlar: **"Senaryo"** (textarea — boş bırakılırsa model yazar), **"Araştır"** (onay kutusu), **"Seslendirme"** (onay kutusu, varsayılan açık), **"Üslup"** (seçim).
- Video üretildiğinde: player + "Storyboard videosu üretildi" etiketi + kullanılan ses motoru + sahne sayısı. Pembe ekran hiçbir koşulda gösterilmez.

---

## 7. Dürüstlük kuralları (değişmez)

1. Motor erişilemiyorsa → job `failed`, `error` = "storyboard motoru erişilebilir değil (…)" — **pembe ekran üretilmez**.
2. Gerçek AI video üreticisi yoksa → `not_configured` (net), sahte `completed` yok.
3. Üretilen her video `meta.renderer` ile etiketlenir: `storyboard-2d` (bizim motorumuz) veya `placeholder-slideshow` (yalnızca renk+metin).
4. `meta` içinde: kullanılan model, araştırma kaynakları, üretilen storyboard JSON, ses motoru, fps/kare/süre.
5. Film World branch'inin mevcut kuralı korunur: bilinmeyen alan/bad type reddedilir, mutation olmaz; yeni endpoint'ler auth + ownership zorunlu.

---

## 8. Doğrulama planı

**Rust (`cargo test`, `cargo clippy`):**
- Storyboard parse: geçerli/kapalı şema, bilinmeyen alan reddi, süre/aralık doğrulama.
- Kare üretimi determinizmi: aynı girdi → aynı kare (hash).
- Sahne/beat zamanlaması, kamera hareketi sınırları.
- TTS arka uç seçimi ve `none` fallback'i.
- mp4 üretimi: küçük çözünürlükte (160x120) uçtan uca test; `ffprobe` ile süre/kare sayısı doğrulaması.

**Django (mevcut test düzeni):**
- `nvidia` sağlayıcı artık local'e sessizce devretmiyor → `not_configured`.
- Sağlayıcı geçişleri `meta.fallback_from/fallback_reason` yazıyor.
- `storyboard_script` verildiğinde LLM **çağrılmıyor**.
- `research=true` → web araması çağrılıyor; arama başarısızsa senaryo yine üretiliyor.
- Motor kapalıyken endpoint net hata döndürüyor, `VideoJob` `failed`.

**Uçtan uca (elle):**
- Gerçek mp4 üretimi → 0. kare PNG çıkarılıp **görsel doğrulama** (pembe değil, sahne var).
- Ses: mp4'te ses akışı var mı (`ffprobe`), altyazı metni görünüyor mu.
- Motor durdurulur → Studio'da net hata, pembe ekran yok.

---

## 9. Aşamalar

| Aşama | Kapsam | Çıktı |
|---|---|---|
| **Faz 1** | Rust motor (2D storyboard + TTS + altyazı + mp4), Django entegrasyonu, dürüstlük düzeltmeleri, LLM 410 düzeltmesi | "Video oluştur" gerçek içerikli video üretir |
| **Faz 2** | 3D mod (glTF varlıkları, gerçek kamera, ışık), Film World shot'larından storyboard üretimi | Storyboard JSON'dan 3D video |
| **Faz 3** | Piper Türkçe ses modeli (kullanıcı onayıyla indirme), müzik/ambiyans, video export ayrı işlem | Ses kalitesi + prodüksiyon |

---

## 10. Riskler ve açık noktalar

1. **Türkçe TTS**: Piper `tr_TR-fairvox-medium` ile karşılanıyor (Faz 1'de kurulur, onaylandı). Kurulum tek seferlik indirme (~60 MB model + `piper.exe`). Model kurulamazsa motor SAPI'ye düşer ve sonuçta `audio.engine` bunu açıkça bildirir; altyazı her zaman üretilir.
2. **3D render karmaşıklığı** (Faz 2): headless GPU'suz Rust 3D render ciddi iş; gerekirse Faz 2'de tarayıcı/Three.js kare toplama yoluna geçilir. Storyboard sözleşmesi bu yönü açık bırakır.
3. **ffmpeg bağımlılığı**: paketlenmiş binary var; Rust motoru onu kullanır. Yeni kurulum gerektirmez.
4. **LLM 410**: senaryo üretimi buna bağlı; Faz 1'in ön koşulu olarak düzeltilecek.
5. **Sorumluluk sınırı**: bu motor "AI tarafından üretilmiş fotoreal video" değildir; storyboard/animasyon videosudur. Arayüz ve metinlerde bu ayrım açık tutulacak.

---

## 11. Onaylanmış kararlar (2026-12-08)

| Soru | Karar |
|---|---|
| Tasarım dokümanı | **Onaylandı** — binding. |
| Rust projesinin yeri | EMOG reposu içinde: `emog/services/storyboard-engine/` (self-contained Cargo projesi). |
| "Araştır" varsayılanı | **Kapalı** — kullanıcı kutusu işaretlemedikçe web araması yapılmaz. |
| Faz 1 TTS arka ucu | **Piper Türkçe dahil**: `piper.exe` + `tr_TR` ses modeli kurulum adımı Faz 1'in parçası (indirme kullanıcı onayıyla; onay bu kararla verildi). SAPI yedek arka uç olarak kalır; `none` her zaman mümkündür. |

Piper kurulumu tek seferlik bir adımdır: `piper.exe` (Windows build) + `tr_TR-fairvox-medium.onnx` (+ `.onnx.json`) indirilir ve `services/storyboard-engine/vendor/piper/` altına yerleştirilir. Motor Piper'ı **CLI olarak** çağırır (stdin → WAV); ses modeli/kurulum eksikse motor SAPI'ye düşer ve sonuçta `audio.engine` ile hangisinin kullanıldığı **dürüstçe** raporlanır. Altyazı her durumda üretilir.

---

## 12. Uygulama notları

Uygulamadaki kurulum betiği repo kökündeki `scripts/setup_piper.ps1` dosyasıdır ve
gerçek model adı `tr_TR-dfki-medium.onnx`'dir. Ayrıntılı kurulum, API ve lisans
notları `services/storyboard-engine/README.md` içindedir.

### Motoru başlatma

Release derleme ve yerel motor başlatma, repo kökünden:

```powershell
& 'C:\Program Files\Git\bin\bash.exe' -lc "cargo build --release --manifest-path services/storyboard-engine/Cargo.toml"
$env:EMOG_STORYBOARD_BIND = '127.0.0.1:8787'
$env:EMOG_STORYBOARD_ENGINE_TOKEN = 'test-engine-token-local'
$env:EMOG_STORYBOARD_FFMPEG = 'C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe'
$proc = Start-Process -FilePath 'services/storyboard-engine/target/release/storyboard-engine.exe' `
  -WorkingDirectory (Get-Location) `
  -RedirectStandardOutput "$env:TEMP\storyboard-engine-stdout.log" `
  -RedirectStandardError "$env:TEMP\storyboard-engine-stderr.log" `
  -PassThru -WindowStyle Hidden
$proc.Id
```

Piper başarılı çağrılarda da stderr'e yazabildiği için Windows PowerShell'de
stdout/stderr'i ayrı dosyalara yönlendiren `Start-Process` yolu kullanılır. Aynı
bind adresinde ikinci motor örneği başlatılmamalıdır.

### Örnek HTTP çağrıları

Health token gerektirmez. Diğer uçlar, motorda token ayarlı olduğundan aynı token'ı
`X-Engine-Token` header'ında ister:

```powershell
curl.exe -sS http://127.0.0.1:8787/v1/health

$storyboard = Get-Content 'services/storyboard-engine/tests/fixtures/storyboard_valid.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$json = @{ storyboard = $storyboard; fps = 24; width = 640; height = 360 } | ConvertTo-Json -Depth 100 -Compress
$requestPath = Join-Path $env:TEMP 'storyboard-render-request.json'
[IO.File]::WriteAllText($requestPath, $json, (New-Object Text.UTF8Encoding($false)))
$render = curl.exe -sS -X POST 'http://127.0.0.1:8787/v1/render' `
  -H 'Content-Type: application/json' `
  -H "X-Engine-Token: $env:EMOG_STORYBOARD_ENGINE_TOKEN" `
  --data-binary "@$requestPath" | ConvertFrom-Json
$render.job_id

curl.exe -sS -H "X-Engine-Token: $env:EMOG_STORYBOARD_ENGINE_TOKEN" `
  "http://127.0.0.1:8787/v1/render/$($render.job_id)"
```

### Django'nun motora bağlanması

Django sürecinin ortamında şu gerçek settings anahtarları kullanılır:

```powershell
$env:EMOG_STORYBOARD_ENGINE_URL = 'http://127.0.0.1:8787'
$env:EMOG_STORYBOARD_ENGINE_TOKEN = 'test-engine-token-local'
$env:EMOG_STORYBOARD_TIMEOUT = '30'
$env:EMOG_STORYBOARD_VIDEO_TIMEOUT = '300'
```

`EMOG_STORYBOARD_TIMEOUT` render/durum gibi genel HTTP çağrılarına,
`EMOG_STORYBOARD_VIDEO_TIMEOUT` yalnızca MP4 indirmeye uygulanır. Sağlık probu
`agent_app/storyboard/provider.py` içinde 2 saniyedir ve sağlık sonucu 5 saniye
önbelleklenir. Django ile motor aynı `EMOG_STORYBOARD_ENGINE_TOKEN` değerini
paylaşmalıdır; üretimde boş token bırakılmamalıdır.
