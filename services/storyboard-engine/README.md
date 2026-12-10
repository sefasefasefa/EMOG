# EMOG Storyboard Engine

Rust tabanlı, ayrı HTTP servisi olarak çalışan 2D storyboard video üreticisidir.
Kapalı şemalı bir storyboard JSON'unu procedural/geometrik sahneler, kamera
hareketleri, karakter siluetleri ve Türkçe altyazılarla H.264 MP4'e dönüştürür.
Dialogue/narration beat'lerini Piper veya Windows SAPI ile seslendirip AAC ses
akışını videoya ekler. Django senaryo planlama ve iş takibini yapar; bu servis
yalnızca renderer'dır.

> Çıktı yapay zekâ ile üretilmiş fotogerçekçi pikseller değil, **procedural 2D
> storyboard/animasyondur**. 3D renderer bu Faz 1 kapsamında yoktur.

## Nasıl çalışır (modüler mimari)

Motor **ayrı bir uygulama değil, aynı deponun içinde modüler bir birimdir**:

- **EMOG ile birlikte:** `start.bat` / `start.sh` motoru otomatik başlatır
  (eski prosesleri kapatır, gerekirse `cargo build --release --offline` ile
  derler, `EMOG_STORYBOARD_BIND` ile `127.0.0.1:8791`'de açar ve
  `/v1/health` bekler). Django bu adrese `EMOG_STORYBOARD_ENGINE_URL` ile
  bağlanır; Studio'da motor durumu üst barda görünür.
- **Tek başına:** EMOG çalışmasa bile bu dizin bağımsızdır —
  `cd services/storyboard-engine && cargo run --release` (veya derlenmiş
  `target/release/storyboard-engine.exe`) motoru açar. Django'ya hiçbir
  bağımlılığı yoktur; yalnızca HTTP (`/v1/*`) ve env değişkenleri ile konuşur.
- `vendor/` (crate kaynakları + piper) `.gitignore` altındadır; bu makinede
  hazırdır, bu yüzden `--offline` derleme çalışır. Taze bir clone'da
  `vendor/` yoksa düz `cargo build` (ağ) gerekir.

## Ön koşullar

- Rust stable (MSVC) ve Cargo
- Windows'ta çalıştırma örneği için PowerShell
- ffmpeg çalıştırılabilir dosyası
- Gerçek Türkçe TTS için Piper ve `tr_TR-dfki-medium` modeli

### Piper kurulumu

Repo kökünden kurulum betiğini çalıştırın:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup_piper.ps1
```

Betik idempotenttir; geçerli dosyaları yeniden indirmez. Piper'ı ve DLL'lerini
`services/storyboard-engine/vendor/piper/` altına, model ile model yapılandırmasını
şu konumlara kurar ve boyut/çalışma zamanı doğrulaması yapar:

```text
services/storyboard-engine/vendor/piper/piper.exe
services/storyboard-engine/vendor/piper/models/tr_TR-dfki-medium.onnx
services/storyboard-engine/vendor/piper/models/tr_TR-dfki-medium.onnx.json
```

Piper yoksa Windows SAPI kullanılabilir; manifest ve health yanıtı gerçekte
kullanılan/bulunan motorları bildirir.

### ffmpeg ve lisans

`EMOG_STORYBOARD_FFMPEG` ile mevcut bir ffmpeg dosyasını açıkça göstermek en
deterministik seçenektir. Bu makinede doğrulanan imageio-ffmpeg yolu:

```text
C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe
```

Bu paketlenmiş binary **GPL build**'dir. Yeniden dağıtım veya ticari kullanım
öncesinde ffmpeg ve bağlı codec kitaplıklarının GPL/lisans yükümlülükleri
değerlendirilmelidir; uygulamanın kendi lisansı ffmpeg lisansını ortadan
kaldırmaz.

## Derleme ve test

Repo kökünden:

```powershell
& 'C:\Program Files\Git\bin\bash.exe' -lc "cargo build --release --manifest-path services/storyboard-engine/Cargo.toml"
& 'C:\Program Files\Git\bin\bash.exe' -lc "cargo test --manifest-path services/storyboard-engine/Cargo.toml"
```

Release binary: `services/storyboard-engine/target/release/storyboard-engine.exe`.

## Çalıştırma

Aşağıdaki örnek repo kökünden, yerel doğrulama token'ı ve yukarıdaki ffmpeg yolu
ile çalışır:

```powershell
$env:EMOG_STORYBOARD_BIND = '127.0.0.1:8791'
$env:EMOG_STORYBOARD_ENGINE_TOKEN = 'test-engine-token-local'
$env:EMOG_STORYBOARD_FFMPEG = 'C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe'
$proc = Start-Process -FilePath 'services/storyboard-engine/target/release/storyboard-engine.exe' `
  -WorkingDirectory (Get-Location) `
  -RedirectStandardOutput "$env:TEMP\storyboard-engine-stdout.log" `
  -RedirectStandardError "$env:TEMP\storyboard-engine-stderr.log" `
  -PassThru -WindowStyle Hidden
$proc.Id
```

`Start-Process` kullanımı bilinçlidir: Piper başarılı çağrılarda da stderr'e
yazabilir; Windows PowerShell'de doğrudan `& ... 2>&1` çağrısı bu çıktıyı hata
kaydı gibi ele alabilir. Ayrı stdout/stderr yönlendirmesi bu tuzağı önler.
Aynı adreste zaten bir motor çalışıyorsa ikinci örneği başlatmayın; bind çakışması
oluşur. Motoru durdurmak için başlatırken alınan PID kullanılır:

```powershell
Stop-Process -Id $proc.Id
```

## Motor ortam değişkenleri

Bu değişkenler **Rust motoru sürecinde** okunur (`src/config.rs`):

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `EMOG_STORYBOARD_BIND` | `127.0.0.1:8791` | HTTP dinleme adresi; geçerli bir socket adresi olmalıdır. |
| `EMOG_STORYBOARD_ENGINE_TOKEN` | Yok | Ayarlanırsa health dışındaki uçlarda `X-Engine-Token` zorunlu olur. |
| `EMOG_STORYBOARD_FONT` | Otomatik font bulma | Altyazı ve başlıklarda kullanılacak font dosyası. |
| `EMOG_STORYBOARD_MAX_DURATION` | `300` | İzin verilen en fazla storyboard süresi (saniye). |
| `EMOG_STORYBOARD_MAX_FRAMES` | `3600` | Render isteğindeki en fazla kare bütçesi. |
| `EMOG_STORYBOARD_FFMPEG` | PATH → repo `.venv` imageio-ffmpeg → yok | ffmpeg binary yolu; bulunamazsa health `ffmpeg:false` olur ve render başarısız olur. |

**Açık ffmpeg yolu yetkilidir:** `EMOG_STORYBOARD_FFMPEG` ayarlıysa yalnızca o yol
kontrol edilir. Dosya yoksa veya regular file değilse motor PATH'e ya da başka bir
binary'ye düşmez; ffmpeg yok kabul edilir.

Token ayarlanmazsa korumalı uçlar kimlik doğrulamasız çalışır. Üretimde güçlü bir
token ayarlayın ve aynı değeri Django sürecine verin.

## HTTP API

Health hariç bütün uçlar, `EMOG_STORYBOARD_ENGINE_TOKEN` ayarlıysa
`X-Engine-Token: <token>` header'ı ister; eksik/yanlış token `401` döndürür.

| Yöntem ve yol | Token | İşlev |
|---|---|---|
| `GET /v1/health` | Gerekmez | Motor, renderer, ffmpeg ve gerçek TTS kullanılabilirliğini döndürür. |
| `POST /v1/render` | Ayarlıysa zorunlu | Storyboard + fps/genişlik/yükseklik isteğini kuyruğa alır; `202` ve `job_id` döndürür. |
| `GET /v1/render/{id}` | Ayarlıysa zorunlu | İş durumu, ilerleme, hata ve tamamlanınca manifesti döndürür. |
| `GET /v1/render/{id}/video` | Ayarlıysa zorunlu | Tamamlanan işin MP4 dosyasını indirir; hazır değilse `409` döndürür. |
| `GET /v1/voices` | Ayarlıysa zorunlu | Yalnızca dosyaları gerçekten bulunan TTS seslerini listeler. |

### curl örneği

Health isteği token gerektirmez:

```powershell
curl.exe -sS http://127.0.0.1:8791/v1/health
```

Geçerli fixture'ı render isteğine sararken JSON'u UTF-8 dosyaya yazın; Türkçe
metni PowerShell 5.1'de ANSI olarak okumayın:

```powershell
$storyboard = Get-Content 'services/storyboard-engine/tests/fixtures/storyboard_valid.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$json = @{ storyboard = $storyboard; fps = 24; width = 640; height = 360 } | ConvertTo-Json -Depth 100 -Compress
$requestPath = Join-Path $env:TEMP 'storyboard-render-request.json'
[IO.File]::WriteAllText($requestPath, $json, (New-Object Text.UTF8Encoding($false)))
$render = curl.exe -sS -X POST 'http://127.0.0.1:8791/v1/render' `
  -H 'Content-Type: application/json' `
  -H "X-Engine-Token: $env:EMOG_STORYBOARD_ENGINE_TOKEN" `
  --data-binary "@$requestPath" | ConvertFrom-Json
$render.job_id
curl.exe -sS -H "X-Engine-Token: $env:EMOG_STORYBOARD_ENGINE_TOKEN" `
  "http://127.0.0.1:8791/v1/render/$($render.job_id)"
curl.exe -sS -H "X-Engine-Token: $env:EMOG_STORYBOARD_ENGINE_TOKEN" `
  "http://127.0.0.1:8791/v1/render/$($render.job_id)/video" `
  --output "$env:TEMP\storyboard-video.mp4"
```

## Django bağlantısı

Bu değişkenler **Django sürecinde** okunur (`emog_project/settings.py`,
`agent_app/storyboard/client.py`):

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `EMOG_STORYBOARD_ENGINE_URL` | `http://127.0.0.1:8791` | Django'nun istek göndereceği motor base URL'si. |
| `EMOG_STORYBOARD_ENGINE_TOKEN` | Boş | Motora `X-Engine-Token` olarak gönderilir; motor token'ıyla aynı olmalıdır. |
| `EMOG_STORYBOARD_TIMEOUT` | `30` | Render, durum ve diğer genel HTTP isteklerinin zaman aşımı (saniye); sağlık probu ayrıca 2 saniyedir. |
| `EMOG_STORYBOARD_VIDEO_TIMEOUT` | `300` | Tamamlanan MP4'ü indirme zaman aşımı (saniye). |

Django, motor `ok` ve `ffmpeg` sağlığını doğrulayamadığında storyboard işini
placeholder'a sessizce çevirmez: iş `failed`, `meta.not_configured=true` ve
`meta.renderer=null` olur. Başarılı işte MP4 `media/videos/<VideoJob.id>.mp4`
konumuna indirilir ve `meta.renderer="storyboard-2d"` yazılır.

## Bilinen sınırlamalar

- Yalnızca procedural 2D vardır; 3D veya AI fotogerçekçi piksel üretimi yoktur.
- Render iş dizinleri otomatik temizlenmez; `%TEMP%/storyboard-engine-jobs/`
  altında birikebilir.
- SAPI için ses listesi üretilmez; `/v1/voices` yalnızca doğrulanabilen Piper
  modelini listeler.
- Motor token'ı boş bırakılırsa health dışındaki uçlar da kimlik doğrulamasızdır;
  üretimde token zorunlu tutulmalıdır.
- Storyboard şeması **iki kez** doğrulanır: Django isteği göndermeden önce
  (`agent_app/storyboard/schema.py`), motor isteyi kabul ederken
  (`src/schema.rs`). Birden fazla alan hatalıysa raporlanan hata Django
  tarafındaki doğrulamaya bağlıdır; motor aynı hatalı gövdeyi kendi kurallarıyla
  reddedebilir.
- HTTP katmanı iki durum tipi kullanır: `AppState` yalnızca `Config` taşır,
  iş kuyruğu `router_with_job_store` çağrısıyla `Arc<JobStore>` olarak enjekte
  edilir (`RouterState`). Yeni bir uç eklerken iş deposuna ihtiyaç duyuyorsa
  `RouterState` üzerinden erişilmelidir.
