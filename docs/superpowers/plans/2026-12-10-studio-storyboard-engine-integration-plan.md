# Studio Storyboard Motoru Entegrasyonu — Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `feat/storyboard-engine` dalındaki Rust storyboard motorunu main'e merge edip, `start.bat`/`start.sh` ile tek komutta otomatik başlatılan, ama tek başına da `cargo run` ile çalıştırılabilen modüler bir birim haline getirmek; motor durumu ve çıktıları EMOG Studio'da görünsün.

**Architecture:** Motor `services/storyboard-engine/` içinde bağımsız Rust crate'i olarak kalır (sıfır Django bağımlılığı, HTTP `/v1/*` + env ile konuşur). Django tarafı `agent_app/storyboard/` katmanıyla motora HTTP client üzerinden bağlanır. Start betikleri motoru eski prosesleri öldürüp, binary/derleme ile başlatıp `/v1/health` bekler. Studio'ya hafif bir `api/studio/engine-status/` endpoint'i + başlık göstergesi eklenir.

**Tech Stack:** Rust (stable MSVC, cargo, vendored crates), ffmpeg (imageio-ffmpeg binary), Piper TTS (opsiyonel, SAPI fallback), Django + waitress, Python requests, PowerShell (Windows proses yönetimi), Git Bash (start.sh).

**Spec:** `docs/superpowers/specs/2026-12-10-studio-storyboard-engine-integration-design.md` (builder-check düzeltmeleri dahil). Bağlı üst spec: dal üzerindeki `2026-12-08-emog-storyboard-engine-design.md`.

## Global Constraints

- Motor portu **8791** olacak (8787 bu makinede ilişkisz bir node prosesince dolu): `EMOG_STORYBOARD_BIND=127.0.0.1:8791`, `EMOG_STORYBOARD_ENGINE_URL=http://127.0.0.1:8791`.
- Motor API rotaları daldaki kontratla sabit: `/v1/render`, `/v1/render/{id}`, `/v1/render/{id}/video`, `/v1/voices`, `/v1/health`; token header'ı **`X-Engine-Token`**.
- Motor tarafına yeni `OUTPUT_DIR` env'i eklenmeyecek; mp4 Django tarafından `/v1/render/{id}/video` ile indirilip `media/videos/` altına yazılır.
- Port me busy ise start betiği uyarı verir ve motoru atlar; `.env` otoritedir, otomatik port ataması yok.
- `services/storyboard-engine/.gitignore` zaten `target/` ve `vendor/`ı ignore ediyor — binary/piper commit edilmeyecek.
- Her task sonunda commit + `git push origin main` (remote: https://github.com/sefasefasefa/EMOG.git). Sadece ilgili dosyaları `git add` et (`git add -A` yasak — `.env`, db, loglar vs. kirlenmesin).
- Çalışan sunucuyu kırmamak: doğrulamalar `start.sh` ile arka planda; SQLite kilit hatası sayacı 0 kalmalı.
- Yedek: `C:\Users\Administrator\Desktop\emog_yedek_20261124_101505` (dokunma).
- Python: `C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe`; Git Bash: `C:\Program Files\Git\bin\bash.exe`; cargo: `C:\Users\Administrator\.cargo\bin\cargo.exe`.
- PowerShell'de `&&` yok (`;` kullan), `grep`/`tail` alias'lı (Git Bash veya `Select-String` kullan).

## Review Focus

1. **Port çakışması** — 8791 me busy olursa motor sessizce yanlış porta bağlanmamalı → start betiği uyarı + atlama; test: config env okuma testi (dalda mevcut, 8791'e güncellenir).
2. **Motor kapalıyken Studio** — pembe ekran/boş yanıt yok, net "motor kapalı" mesajı + durum göstergesi gri → `engine-status` endpoint testleri (up/down/timeout).
3. **Merge regresyonu** — main'deki SQLite kilit fix'i (`serialize_db_writes`, `error_tracking`) merge sonrası çalışmaya devam etmeli → merge sonrası `manage.py test agent_app.tests_storyboard_engine` + kilit sayacı 0.
4. **Path traversal / şema** — motor girdisi kapalı şema ile doğrulanmalı (daldaki `tests/api_contract.rs` merge sonrası yeşil olmalı).
5. **start betiği idempotentliği** — tekrar çalıştırmada eski motor prosesleri öldürülmeli, kendini öldürmemeli (CommandLine filtresi kendini hariç tutmalı) → manuel doğrulama + log.

---

### Task 1: `feat/storyboard-engine` dalını main'e merge et

**Files:**
- Modify: merge commit (tüm dal dosyaları: `services/storyboard-engine/`, `agent_app/storyboard/`, `agent_app/video_generation.py`, `agent_app/video_views.py`, `agent_app/views.py`, `agent_app/chat_media.py`, `agent_app/templates/agent_app/studio.html`, `emog_project/settings.py`, `.env.example`, `agent_app/tests_storyboard_engine.py`, `scripts/setup_piper.ps1`, docs)

**Interfaces:**
- Consumes: main HEAD (temiz worktree), dal `feat/storyboard-engine` (merge-base `22d5b8be`; main'de base'den beri değişen: sadece `error_tracking.py`, `whatsapp_views.py` → çakışma beklenmez)
- Produces: main üzerinde merge commit; `agent_app.storyboard` paketi import edilebilir; `StoryboardProvider` `PROVIDER_CLASSES["storyboard"]` olarak kayıtlı

- [ ] **Step 1:** Çakışma dry-run: `git -C 'C:\Users\Administrator\Desktop\emog' merge-tree --write-tree main feat/storyboard-engine` → çakışma yoksa devam
- [ ] **Step 2:** Merge: `git merge --no-ff feat/storyboard-engine -m "feat(studio): merge storyboard-engine (Rust render motoru + Django katmani)"`
- [ ] **Step 3:** Doğrula: `.venv\Scripts\python.exe manage.py check` exit 0; `.venv\Scripts\python.exe manage.py test agent_app.tests_storyboard_engine --verbosity=1` OK (port hâlâ 8787 default → bu taskta port değişmiyor, testler geçmeli)
- [ ] **Step 4:** `git push origin main`; `git status -sb` → `## main...origin/main`

### Task 2: Portu 8787 → 8791 olarak hizala (engine + Django + env + testler)

**Files:**
- Modify: `services/storyboard-engine/src/config.rs` (varsayılan bind), `emog_project/settings.py` (`VIDEO_GENERATION` storyboard varsayılanları), `agent_app/video_generation.py` (`_cfg` storyboard_engine_url varsayılanı), `.env.example` (EMOG_STORYBOARD_* blokunu 8791'e çek), `.env` (untracked, makine-local: blok yoksa ekle — dosyayı ezme, ekle), `agent_app/tests_storyboard_engine.py` (8787 bekleyen testler → 8791)
- Test: `services/storyboard-engine/tests/api_contract.rs` (varsa 8787 geçen yerler), `agent_app/tests_storyboard_engine.py`

**Interfaces:**
- Consumes: Task 1 merge sonucu; env isimleri: `EMOG_STORYBOARD_BIND`, `EMOG_STORYBOARD_ENGINE_URL`, `EMOG_STORYBOARD_ENGINE_TOKEN`, `EMOG_STORYBOARD_FFMPEG`
- Produces: her iki taraf da varsayılan olarak 8791 kullanır; `.env` makinede 8791'i set eder

- [ ] **Step 1:** `config.rs` ve Django tarafı varsayılanlarını 8791'e değiştir (grep ile tüm `8787` geçen yerleri bul: `grep -rn "8787" services/storyboard-engine agent_app emog_project .env.example`)
- [ ] **Step 2:** `.env.example`'a blok: `EMOG_STORYBOARD_BIND=127.0.0.1:8791`, `EMOG_STORYBOARD_ENGINE_URL=http://127.0.0.1:8791`, `EMOG_STORYBOARD_ENGINE_TOKEN=`, `EMOG_STORYBOARD_FFMPEG=<imageio-ffmpeg binary yolu>`; `.env`'e aynı blok (varsa güncelle)
- [ ] **Step 3:** Testleri güncelle (8787 → 8791 bekleyen assertion'lar)
- [ ] **Step 4:** Doğrula: `cargo test --manifest-path services/storyboard-engine/Cargo.toml` yeşil; `manage.py test agent_app.tests_storyboard_engine` OK; `manage.py check` exit 0
- [ ] **Step 5:** Commit (yalnızca yukarıdaki dosyalar) + push

### Task 3: start.bat / start.sh'e motor yaşam döngüsü bölümü ekle

**Files:**
- Modify: `start.bat`, `start.sh`

**Interfaces:**
- Consumes: Task 2'deki env isimleri; motor binary: `services/storyboard-engine/target/release/storyboard-engine.exe`; health: `GET http://127.0.0.1:8791/v1/health`
- Produces: start betikleri motoru otomatik başlatır; özet ekranında motor adresi listelenir

- [ ] **Step 1:** `start.sh` (Git Bash, satır ~84'ten sonra, waitress `exec`'den önce) blok ekle:
  - eski motor proseslerini kapat: PowerShell `Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*storyboard-engine*' -and $_.ProcessId -ne $PID }` (start betiğinin kendi command line'ı `storyboard-engine` içerebilir — kendini hariç tut)
  - binary varsa `services/storyboard-engine/target/release/storyboard-engine.exe` kullan; yoksa `cargo build --release --offline` (vendor ile; cargo yoksa uyarı + atla)
  - `scripts/setup_piper.ps1` idempotent çağr (yalnızca atlama: piper yoksa SAPI fallback kabul)
  - motoru arka planda başlat: `EMOG_STORYBOARD_BIND`, `EMOG_STORYBOARD_ENGINE_TOKEN`, `EMOG_STORYBOARD_FFMPEG` env'leri `.env`'den oku (basit parse: `grep`/`cut` ile) ve `nohup ... &`
  - health bekle: 30 sn döngü `curl -sf http://127.0.0.1:8791/v1/health`; başarılıysa "Storyboard motoru: http://127.0.0.1:8791" yaz, port me busy/health gelmezse uyarı + devam (Django yine başlar)
- [ ] **Step 2:** `start.bat`'e aynı mantık (PowerShell kill deseni mevcut WhatsApp bölümündeki gibi; başlatma `start "" /min` + env set; health için `powershell Invoke-WebRequest` döngüsü; özet ekranına `- Storyboard motoru: http://127.0.0.1:8791` satırı)
- [ ] **Step 3:** Doğrula: `bash start.sh` arka planda; 30 sn sonra `curl -s http://127.0.0.1:8791/v1/health` 200 ve waitress 8002 HTTP 200; tekrar çalıştırınca eski motor procesosu öldürür (logda tek motor processusu)
- [ ] **Step 4:** Commit + push

### Task 4: Studio motor durum göstergesi (endpoint + UI + testler)

**Files:**
- Modify: `agent_app/scene_views.py` (yeni `engine_status_api`), `agent_app/urls.py` (`path('api/studio/engine-status/', scene_views.engine_status_api, name='studio_engine_status')` — scene API'lerinin yanına, satır ~199 civarı), `agent_app/templates/agent_app/studio.html` (başlık/bölüm göstergesi + JS fetch)
- Create: `agent_app/tests_studio_engine_status.py`

**Interfaces:**
- Consumes: `settings.VIDEO_GENERATION["storyboard_engine_url"]` + `["storyboard_engine_token"]`; scene API'lerinin auth deseni (scene_views'deki dekoratör/pattern — uy)
- Produces: `GET /api/studio/engine-status/` → `{"engine": "up"|"down", "url": ..., "detail": ...}`; motor `/v1/health`'e 2 sn timeout ile ping atar, `X-Engine-Token` header'ı gönderir; studio.html bu endpoint'i yüklenince çeker ve yeşil/gri nokta + metin gösterir

- [ ] **Step 1:** Test yaz (`tests_studio_engine_status.py`): requests.get mock'lu üç durum — health 200 → `engine=="up"`; ConnectionError → `"down"`; token varsa header'ın `X-Engine-Token` olduğu. Auth: scene API'leriyle aynı (login zorunlu) testi.
- [ ] **Step 2:** Testleri çalıştır, fail gör
- [ ] **Step 3:** `engine_status_api` view'ını scene_views.py'ye ekle (mevcut auth dekoratörü ile), urls.py'ye path ekle
- [ ] **Step 4:** studio.html'ye gösterge: sayfa yüklenince `fetch('/api/studio/engine-status/')` → header'daki (veya Media sekmesindeki) nokta yeşil/gri + `Motor: çalışıyor/kapalı` metni
- [ ] **Step 5:** Doğrula: testler geçer; `manage.py check` exit 0; motor çalışırken endpoint `up`, motor durdurulunca `down` (manuel curl)
- [ ] **Step 6:** Commit + push

### Task 5: Motor README'sine "tek başına çalıştırma" bölümü

**Files:**
- Modify: `services/storyboard-engine/README.md`

**Interfaces:**
- Produces: README'de (1) EMOG ile birlikte otomatik başlatma (start.bat/start.sh, port 8791), (2) tek başına çalıştırma: `cd services/storyboard-engine && cargo run --release` (veya `target/release/storyboard-engine.exe`), env: `EMOG_STORYBOARD_BIND`, `EMOG_STORYBOARD_ENGINE_TOKEN`, `EMOG_STORYBOARD_FFMPEG`, `EMOG_STORYBOARD_FONT`; vendor notu (bu makinede hazır, taze clone'da `cargo build` ağa gereksinim duyar), API özeti `/v1/*`

- [ ] **Step 1:** Bölümü ekle
- [ ] **Step 2:** Commit + push

### Task 6: Tam doğrulama + final push

- [ ] **Step 1:** `cargo test --manifest-path services/storyboard-engine/Cargo.toml` → yeşil
- [ ] **Step 2:** `.venv\Scripts\python.exe manage.py test agent_app.tests_storyboard_engine agent_app.tests_studio_engine_status --verbosity=1` → OK; `manage.py check` exit 0
- [ ] **Step 3:** Tam önyükleme: `bash start.sh` arka planda; 40 sn sonra: `Invoke-WebRequest http://127.0.0.1:8002/` → 200; `curl http://127.0.0.1:8791/v1/health` → 200; `/api/studio/engine-status/` (login ile) → `up`; `/studio/` → 200 (login sonrası)
- [ ] **Step 4:** Duman testi: Django test client veya API ile küçük storyboard senaryosu (`"Ali: Merhaba. Dışarıda yağmur yağıyor."`, süre 3 sn, tts kapalı) → job tamamlanır, sonuç `renderer == "storyboard-2d"`, mp4 `media/videos/` altında; Studio Media listesinde görünür
- [ ] **Step 5:** Regresyon: start logunda `database is locked` sayısı 0; `git status -sb` → main == origin/main; tüm task commit'leri push'lu
- [ ] **Step 6:** Özet: neler değişti, nasıl çalıştırılır (start.bat tek komut / tek başına `cargo run`), port, rollback (merge revert + motor opsiyonel)
