# Studio Storyboard Motoru Entegrasyonu — Rust + Django, modüler, tek komutla başlatılan

**Tarih:** 2026-12-10
**Durum:** Taslak — kullanıcı onayı bekleniyor
**Bağlı üst spec:** `docs/superpowers/specs/2026-12-08-emog-storyboard-engine-design.md` (dal `feat/storyboard-engine` üzerindeki mevcut tasarım; çeliştiği yerde bu doküman geçerlidir)

---

## 1. Niyet ve neden

Kullanıcı kararı (2026-12-10):

> Studio motoru **Rust** ile yazılacak ve orkestrasyon yine **Django** ile kalacak; **ayrı bir uygulama gibi çalışmayacak** — `start.bat`/`start.sh` tek komutla her şeyi ayağa kaldıracak. Ama kod tarafında **modüler** olacak: ileride EMOG çökerse veya bu kısım büyürse `services/storyboard-engine` tek başına açıp çalıştırılabilir olacak. Çalıştığında sonuçlar **EMOG Studio içinde görünmeli**.

Bu, 2026-12-08 kararının ("ayrı bir uygulama") revizyonudur: motor hâlâ ayrı bir **süreç** (güvenlik ve çökme izolasyonu için), ama ayrı bir **uygulama/deployment** değil — EMOG deposunun içinde, EMOG tarafından başlatılan, ama tek başına da çalışabilen bir birim.

## 2. Hedefler / kapsam dışı / anti-hedefler

### Hedefler
1. `feat/storyboard-engine` dalı main'e merge edilsin (Rust motoru + Django `agent_app/storyboard/` katmanı + Studio Media formu uzantıları + testler).
2. `start.bat` ve `start.sh` motoru otomatik başlatsın: eski motor prosesini kapat, gerekirse derle (cargo + vendor offline), yoksa hazır binary ile başlat, `/health` bekle.
3. Motor modüler kalsın: sıfır Django bağımlılığı; yalnızca HTTP JSON + env değişkenleri; `vendor/` ile offline derlenebilir; `cargo run` ile tek başına açılabilir.
4. Studio'da görünürlük: Media → Video üret formu storyboard alanları (dalda mevcut) + motor durumu göstergesi (çalışıyor/kapalı) + üretilen videonun Studio'da listelenmesi/oynatılması.
5. Motor kapalıyken Studio'da dürüst hata (pembe ekran yok) — dalın mevcut davranışı korunur.

### Kapsam dışı
- Motorun Django proceso gömülmesi (PyO3/maturin).
- 3D render (Faz 2), gerçekçi AI piksel üretimi.
- Mevcut `VideoJob`/provider mimarisinin değiştirilmesi.

### Anti-hedefler
- Motoru Django'ya import ile bağlamak (modülerlik bozulur).
- `start.bat` dışı manuel adım gerektirmek.
- Motor başlatılamazsa Django'nun çökmesi veya sessizce yanlış önizleme üretmesi.
- Port çakışması: bu makinede **8787 zaten dolu** (ilişkisz `node server.mjs`) → motor için ayrı port.

## 3. Mevcut durum (doğrulanmış)

- `main` (HEAD, temiz worktree): Studio'da `media-video-form` var; provider listesinde storyboard yok.
- `feat/storyboard-engine` (merge-base `22d5b8be`, main'den sonra main'de yalnızca `error_tracking.py` + `whatsapp_views.py` değişmiş → **çatışmasız merge bekleniyor**):
  - `services/storyboard-engine/`: kendi `Cargo.toml`/`Cargo.lock`/`vendor/`/`README.md`'si olan bağımsız Rust crate'i; HTTP API (`EMOG_STORYBOARD_BIND`, varsayılan `127.0.0.1:8787`), token auth, job takibi, ffmpeg H.264 encode, TTS (Piper/SAPI) + altyazı; `tests/api_contract.rs` ile kapalı şema doğrulaması.
  - `agent_app/storyboard/`: `client.py` (motora HTTP), `planner.py` (LLM planı + deterministik fallback), `provider.py` (`storyboard` provider, `provider_order`'ın en başında), `schema.py`, `prompts.py`.
  - `video_generation.py` + `settings.py`: `EMOG_STORYBOARD_ENGINE_URL/TOKEN/TIMEOUT` env'leri, `VIDEO_GENERATION` anahtarları.
  - `studio.html`: storyboard senaryosu/stil/TTS alanları + `storyboard-2d` sonuç durumu mesajları.
  - `tests_storyboard_engine.py` (1104 satır) + `scripts/setup_piper.ps1`.
- Port 8787 bu makinede başka bir proses tarafından tutuluyor → motor portu `.env` ile yapılandırılacak (örn. `8791`).

## 4. Yaklaşımlar

| Yaklaşım | Artı | Eksi | Karar |
|---|---|---|---|
| **A — Dalı merge et + start betiklerinde otomatik başlat, motoru modüler bırak** | Tek komut; motor tek başına çalışabilir; dal zaten testli | start betiklerine yeni bölüm; port yönetimi | **SEÇİLDİ** |
| B — Dalı olduğu gibi merge et, motor elle başlatılır | Daha az iş | "Ayrı uygulama" — kullanıcının istemediği | Reddedildi |
| C — Motoru Django'ya göm (PyO3) | Tek proses | Windows'ta derleme kabusu, modülerlik yok, çökme izolasyonu yok | Reddedildi |

## 5. Tasarım

### 5.1 Depo yerleşimi (modülerlik garantisi)
- Motor: `services/storyboard-engine/` — kendi crate'i, kendi `vendor/` (offline `cargo build --offline`), kendi README'si ("tek başına çalıştırma" bölümü güncellenecek), sıfır Python/Django importu.
- İletişim: yalnızca HTTP JSON + env değişkenleri. **Rotalar daldaki kontratla sabit** (`api.rs` + `tests/api_contract.rs` otorite): `POST /v1/render`, `GET /v1/render/{id}`, `GET /v1/render/{id}/video`, `GET /v1/voices`, `GET /v1/health`. Django tarafı: `agent_app/storyboard/client.py`.
- EMOG çökerse: `cd services/storyboard-engine && cargo run --release` (veya derlenmiş exe) motoru tek başına çalıştırır; port/env `.env` ya da komut satırı argümanları ile değişir.

### 5.2 Port ve yapılandırma
- `.env` / `.env.example`: `EMOG_STORYBOARD_BIND=127.0.0.1:8791`, `EMOG_STORYBOARD_ENGINE_URL=http://127.0.0.1:8791`, `EMOG_STORYBOARD_ENGINE_TOKEN`, `EMOG_STORYBOARD_FFMPEG` (imageio-ffmpeg binary yolu, örn. `.venv/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe`).
- Varsayılanlar daldaki 8787 yerine **8791**'e çekilecek (8787 bu makinede ilişkisz bir node prosesince dolu). Port meşgulse: **uyarı ver + motoru atla**, otomatik port ataması yok — `.env` otoritedir.
- Çıktı akışı daldakiyle aynı: job dosyaları motorun kendi geçici dizininde (`%TEMP%/storyboard-engine-jobs/`), nihai mp4 Django tarafından `GET /v1/render/{id}/video` ile indirilip `media/videos/<job_id>.mp4`'e yazılır. Motor tarafına yeni `OUTPUT_DIR` env'i **eklenmeyecek** (path-traversal koruması anlamsızlaşır).

### 5.3 Yaşam döngüsü — start.bat / start.sh
Yeni bölüm (mevcut WhatsApp bölümünün deseniyle, `Get-CimInstance` ile eski prosesleri kapatma deseni korunarak):
1. Eski motor prosesini kapat (CommandLine'de `storyboard-engine` geçen, kendini hariç).
2. Binary bul: `services/storyboard-engine/target/release/storyboard-engine.exe` varsa onu kullan; yoksa ve `cargo` varsa `cargo build --release --offline` (vendor ile); ikisi de yoksa uyarı ver ve atla (Django yine de çalışır, Studio'da motor kapalı görünür).
3. TTS hazırlığı: idempotent `scripts/setup_piper.ps1` çağrılır (Piper yoksa motor Windows SAPI'ye düşer — bu kabul edilebilir).
4. Motoru detached başlat (env: `EMOG_STORYBOARD_BIND`, `EMOG_STORYBOARD_ENGINE_TOKEN`, `EMOG_STORYBOARD_FFMPEG`).
5. `GET /v1/health` 200 bekle (maks. ~30 sn); başarılıysa "Storyboard motoru: http://127.0.0.1:8791" yaz.
5. Django/waitress bölümü aynen kalır; en sonda tek özet ekranı (WhatsApp + Django + Motor adresleri).

### 5.4 Studio görünürlüğü
- Dalın getirdiği: Media → Video üret formuna `storyboard_script`, `style`, `research`, `tts` alanları; iş tamamlanınca `storyboard-2d` renderer + TTS motoru ile durum mesajı; hata durumunda net mesaj.
- Eklenecek (küçük): Studio'ya motor durum göstergesi — yeni hafif endpoint (mevcut `/api/...` düzenine uygun urls dosyasına, örn. `agent_app/urls.py` içindeki scene API'lerinin yanına; trailing-slash kuralı mevcut düzenle aynı) → Django motor `/v1/health`'e ping atar (2 sn timeout) → studio.html başlığına yeşil/gri nokta + "Motor: çalışıyor/kapalı". Bu, "çalıştığında EMOG Studio'da görünür" hedefinin kanıtıdır.

### 5.5 Güvenlik
- Motor localhost'a bind eder; token boş değilse **`X-Engine-Token` header'ı** zorunlu (daldaki `api.rs` + `client.py` + kontrat testleri otorite).
- Girdi şeması kapalı (`schema.rs` + `tests/api_contract.rs`); bilinmeyen alan reddedilir.
- Çıktı yolu job id ile sınırlandırılır, path traversal koruması dalda mevcut (engine.rs).

### 5.6 Doğrulama planı
- `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → yeşil.
- `manage.py test agent_app.tests_storyboard_engine` + `manage.py check` → yeşil.
- `start.sh` ile tam önyükleme: waitress 8002 + motor 8791 `/v1/health` 200 + `/studio/` 200 (login sonrası) + engine-status endpoint'i motoru "çalışıyor" diyor. (Not: start.bat'te Django portu 8000, start.sh'te 8002 — bu mevcut durum, bu task'a ait değil.)
- Duman testi: küçük bir storyboard senaryosu ile video job'u → Studio Media'da `storyboard-2d` olarak görünür.
- Regresyon: WhatsApp kilit hatası sayacı 0 kalmalı (mevcut `serialize_db_writes` koruması dala merge ile korunuyor — dal base'den sonra main'de değişen dosyalar farklı).
- Commit + push: merge commit'i + entegrasyon commit'i ayrı ayrı; `main == origin/main`.

### 5.7 Rollback
- Yedek: `C:\Users\Administrator\Desktop\emog_yedek_20261124_101505` + merge commit'i `git revert` edilebilir; motor opsiyoneldir (kapalıyken Django çalışır, Studio'da dürüst hata verir).

## 6. Builder'a açık noktalar
- Port: 8791 uygun görünüyor; `.env` otorite olacak.
- start betiklerinde derleme (cargo build) ilk koşuda ~dk sürebilir; önbellek `target/` ile sonraki başlatmalar anlık.
- Studio durum göstergesi için tek yeni endpoint + tek HTML etiketi yeterli.
