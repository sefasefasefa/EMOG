# WhatsApp Pairing Resilience Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pairing kodu akışını zaman aşımına düşmeden, otomatik ve sınırlı biçimde kurtaran; kopma sebebini net loglayan; kullanıcı başına ayrı ve korunan oturumları koruyan bir sistem kurmak.

**Architecture:** Baileys soketi hazır olmadan kod isteyen mevcut 600 ms'lik sabit gecikme, soket hazırlığı + 15 sn kod timeout'u ile değiştirilir. Başarısız denemede oturum temizlenir, azami 3 denemeyle arka planda yeniden kod istenir ve sonuç webhook ile Django'ya taşınır. Oturum dosyaları kullanıcı başına ayrı dizinde tutulur, izinleri kısıtlanır ve isteğe bağlı AES-256-GCM ile şifrelenir. Django/frontend bu durumları geri sayım ve net hata mesajlarıyla gösterir.

**Tech Stack:** Node 18+, Baileys 6.7.24, Express/socket.io, `node:test`, Django 5.x, SQLite, vanilla JS (inline template script).

**Spec:** `docs/superpowers/specs/2026-11-26-whatsapp-pairing-resilience-design.md` (bu planla birlikte yazıldı; aşağıdaki Global Constraints ve Review Focus tasarımın uygulanabilir kısmıdır).

## Global Constraints

- Node ≥18; Baileys sürümü 6.7.24; test koşucusu `node --test` (`whatsapp_service/`).
- Her kullanıcının oturumu yalnızca `SESSION_DIR/user_<userId>` dizininde tutulur; `userId` doğrulanmadan dizin yolu oluşturulmaz; kullanıcılar arası oturum paylaşımı yoktur.
- Pairing denemesi kullanıcı başına en fazla **3** ile sınırlıdır (WhatsApp geçici engel riski); kod timeout'u **15 sn**, soket hazırlık timeout'u **10 sn**, frontend istek timeout'u **25 sn**; arayüz geri sayımı **120 sn**.
- `creds.json` / oturum anahtarları loglara, webhook'lara veya responses asla yazılmaz; yalnızca hata kodu ve açıklaması taşınır.
- Arayüz metinleri Türkçe; mevcut sınıf adları ve dosya yolları korunur.
- Çalışma ağacında kullanıcıya ait commit edilmemiş değişiklikler var; yalnızca hedefli `edit` yapılır, dosyalar toptan ezilmez.
- Django test komutu: `python manage.py test agent_app.tests_whatsapp`; Node test komutu: `cd whatsapp_service && node --test`.

## Review Focus

- Koparılmış (logged_out / 401) cihaz oturumu yeniden restore edilmemeli ve yeniden bağlanma planlanmamalı → `session-store.test.js` temizlik testi + `tests_whatsapp.py` webhook `logged_out` testi.
- `requestPairingCode` hiç çözülmezse istek 15 sn içinde sonuçlanmalı ve sınırlı retry başlamalı → `pairing.test.js` fake-socket timeout testi.
- `lastDisconnect` 428/515 gibi kodları loglanmalı ve arayüzde ham "Connection Closed" yerine okunabilir sebep görünmeli → `pairing.test.js` `describeDisconnect` testi + Django status payload testi.
- `userId` ile dizin traversal (`../`) yapılmamalı, oturumlar çapraz kullanılmamalı → `session-store.test.js` path-validation testi.
- Şifreleme anahtarı yanlış/eksikse servis çökmemeli, eski düz metin oturumu okunabilmeli → `session-store.test.js` legacy fallback testi.

---

### Task 1: Pairing zamanlama ve hata sınıflandırma yardımcıları

**Files:**
- Create: `whatsapp_service/src/pairing.js`
- Test: `whatsapp_service/test/pairing.test.js`

**Interfaces:**
- Produces: `waitForSocketReady(sock, timeoutMs = 10000) -> Promise<boolean>`; `requestPairingCodeWhenReady(sock, phone, opts = {}) -> Promise<string>` (`opts.readyTimeoutMs=10000`, `opts.codeTimeoutMs=15000`); `withTimeout(promise, ms, message) -> Promise`; `describeDisconnect(error) -> { code: number|null, name: string, label: string }`; `pairRetryDelayMs(attempt) -> number|null`; constants `PAIR_MAX_ATTEMPTS = 3`, `PAIR_CODE_TTL_MS = 120000`.

- [ ] **Step 1: Write the failing test**

`whatsapp_service/test/pairing.test.js` içinde `node:test` ile: (a) `waitForSocketReady` `ws.isOpen === true` olduğunda `true`, 30 ms içinde açılmadığında `false`; (b) `requestPairingCodeWhenReady` hazır sokette `'12345678'` döndürüyor, `requestPairingCode` 30 ms askıda kalırsa `Pairing zaman aşımı` hatası veriyor; (c) `describeDisconnect({output:{statusCode:401}}).name === 'loggedOut'`, 428 → `'connectionClosed'`, 515 → `'streamError'`, bilinmeyen → `'unknown'`; (d) `pairRetryDelayMs(1) === 5000`, `(2) === 15000`, `(3) === null`.

- [ ] **Step 2: Run test to verify it fails**

Run: `cd whatsapp_service && node --test test/pairing.test.js`
Expected: FAIL — `Cannot find module '../src/pairing.js'`.

- [ ] **Step 3: Implement `whatsapp_service/src/pairing.js`**

`withTimeout` promise'i `Promise.race` ile yarıştırır ve timer'ı `finally` içinde temizler. `requestPairingCodeWhenReady` önce `waitForSocketReady`, sonra `withTimeout(sock.requestPairingCode(phone), codeTimeoutMs, 'Pairing zaman aşımı')` çağırır. `describeDisconnect` Baileys `DisconnectReason` sayılarını (401, 428, 515) Türkçe `label` ile eşler; `error` boşsa `code: null`. `pairRetryDelayMs` yukarıdaki sabitleri döndürür.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd whatsapp_service && node --test test/pairing.test.js`
Expected: PASS (4 test).

- [ ] **Step 5: Commit**

`git add whatsapp_service/src/pairing.js whatsapp_service/test/pairing.test.js && git commit -m "feat: add pairing timeout and disconnect classification helpers"`

---

### Task 2: Kullanıcı başına oturum deposu ve şifreleme

**Files:**
- Create: `whatsapp_service/src/session-store.js`
- Test: `whatsapp_service/test/session-store.test.js`

**Interfaces:**
- Consumes: Baileys `useMultiFileAuthState`, `initAuthCreds`, `BufferJSON` (`@whiskeysockets/baileys`); Node `crypto`.
- Produces: `sessionDir(userId) -> string`; `clearSession(userId) -> Promise<void>`; `restrictSessionPermissions(dirPath) -> Promise<void>`; `createAuthState(sessionPath) -> Promise<{state, saveCreds}>`; `encryptJson(text, keyHexOrBase64) -> string`; `decryptJson(payload, keyHexOrBase64) -> string`.

- [ ] **Step 1: Write the failing test**

`whatsapp_service/test/session-store.test.js`: (a) `sessionDir('42')` sonucu `.../user_42` ve `sessionDir('../etc')` / `sessionDir('a/b')` hata fırlatıyor; (b) `encryptJson('{"a":1}', KEY)` → `decryptJson` aynı metni veriyor veşifreli çıktı `creds` içermiyor; (c) bozulmuş payload `decryptJson` hata fırlatıyor; (d) `decryptJson` düz metin JSON girdisini anahtar olmadan da okuyabiliyor (legacy fallback); (e) `restrictSessionPermissions` geçici dizinde 0700 mod bırakıyor (Windows'ta best-effort, test mod kontrolünü platforma göre atlıyor).

- [ ] **Step 2: Run test to verify it fails**

Run: `cd whatsapp_service && node --test test/session-store.test.js`
Expected: FAIL — `Cannot find module '../src/session-store.js'`.

- [ ] **Step 3: Implement `whatsapp_service/src/session-store.js`**

`sessionDir` yalnızca `/^[A-Za-z0-9_-]{1,64}$/` kabul eder. `createAuthState`: `WHATSAPP_SESSION_ENCRYPTION_KEY` (32 bayt, hex veya base64) varsa AES-256-GCM ile `creds.json` ve `*-*.json` anahtar dosyalarını şifreli yazan/okuyan bir state döndürür (Baileys `useMultiFileAuthState` ile aynı arayüz; `BufferJSON.replacer/reviver` korunur); okuma önce şifreli, sonra düz metin JSON dener. Anahtar yoksa Baileys'in kendi `useMultiFileAuthState` çağrısı kullanılır. `restrictSessionPermissions` dizin ve dosyalarda `chmod` yapar (hata yutulur). `clearSession` `fs.remove` kullanır.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd whatsapp_service && node --test test/session-store.test.js`
Expected: PASS (5 test).

- [ ] **Step 5: Commit**

`git add whatsapp_service/src/session-store.js whatsapp_service/test/session-store.test.js && git commit -m "feat: isolate and optionally encrypt per-user WhatsApp sessions"`

---

### Task 3: Node servis akışını bağlamak

**Files:**
- Create: `whatsapp_service/src/pairing-flow.js`
- Modify: `whatsapp_service/src/index.js` (imports 16-22, createClient 362-533, connection.update 421-492, status 719-732, pair 870-919, resetClient 703-714, startup 1076-1092, shutdown 1113-1128)
- Test: `whatsapp_service/test/pairing-flow.test.js`

**Interfaces:**
- Consumes: Task 1 ve Task 2'nin tüm dışa açık fonksiyonları.
- Produces: `createPairingState(attempt = 1, now = Date.now()) -> {attempt, startedAt, deadlineAt, nextRetryAt, error}`; `shouldRetry(attempt, maxAttempts = 3) -> boolean`; `buildStatusPayload(entry, now = Date.now()) -> object` (`pairingError`, `retryAttempt`, `nextRetryAt`, `deadlineAt` ekler). `GET /api/status/:userId` artık bu alanları ve `autoReconnect` alanını döndürür; `POST /api/pair/:userId` başarısız ama yeniden denenecekse HTTP 202 `{success:false, retrying:true, attempt, nextAttemptAt, error}` döndürür; son başarısızlıkta 500 `{success:false, error, reasonCode, reasonName}`; webhook `pairing_retry` ve `pairing_failed` olayları gönderilir. `GET /api/whatsapp/service-config/<userId>/` (Django, Bearer token) → `{auto_reconnect: bool}`; servis bunu 60 sn cache ile okur, erişilemezse `true` varsayar.

- [ ] **Step 1: Write the failing test**

`whatsapp_service/test/pairing-flow.test.js` içinde `node:test` ile: (a) `createPairingState(2, 1000)` → `deadlineAt === 1000 + PAIR_CODE_TTL_MS`, `attempt === 2`; (b) `shouldRetry(1) === true`, `shouldRetry(3) === false`; (c) `buildStatusPayload({pairingError:'428', retryAttempt:2, deadlineAt:5000}, 1000)` → `pairingError:'428'`, `retryAttempt:2`, `deadlineAt:5000`; (d) `buildStatusPayload({}, 1000)` bu alanları `null` üretir. Express sunucusu ayağa kaldırılmaz.

- [ ] **Step 2: Run test to verify it fails**

Run: `cd whatsapp_service && node --test test/pairing-flow.test.js`
Expected: FAIL — `Cannot find module '../src/pairing-flow.js'`.

- [ ] **Step 3: Implement index.js değişiklikleri**

`whatsapp_service/src/pairing-flow.js` modülünü yukarıdaki imzalarla yaz. Ardından `index.js` içinde `require('./pairing')`, `require('./session-store')` ve `require('./pairing-flow')` ekle. `createClient` içinde `sessionPath = sessionDir(userId)` ve `createAuthState(sessionPath)` kullan, `restrictSessionPermissions(sessionPath)` çağır. `connection.update` `close` dalında `describeDisconnect(lastDisconnect?.error)` ile kodu/ismi/logu yaz; `auth_failed` dışındaki kopmalarda `getAutoReconnect(userId)` true ise mevcut üstel geri çekilmeyi koru, değilse planlama. Pairing yeniden deneme sırasında `pairingState.set(userId, {attempt, deadlineAt, error, retryTimer})`; `runPairingRetry(userId, phone)` fonksiyonu `resetClient` + `createClient({skipQrWait:true})` + `requestPairingCodeWhenReady` ile kodu webhook/socket üzerinden yeniden yayınlar. `/api/pair` artık `resetClient` → `createClient` → `requestPairingCodeWhenReady` → başarı/yeniden deneme/son hata şeklinde çalışır. `/api/init`, `/api/disconnect`, `/api/refresh-qr`, `logged_out` ve shutdown yollarında bekleyen retry timer'ını iptal et. `/api/status` yeni alanları ekle. `getAutoReconnect` Django service-config endpoint'ini 60 sn cache ile çağırır; hata/timeout (3 sn) durumunda `true` döner.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd whatsapp_service && node --test`
Expected: PASS (tüm Node testleri).

- [ ] **Step 5: Commit**

`git add whatsapp_service/src/pairing-flow.js whatsapp_service/src/index.js whatsapp_service/test/pairing-flow.test.js && git commit -m "feat: self-healing pairing flow with bounded retries and reason logging"`

---

### Task 4: Django durum/model/webhook uyumu

**Files:**
- Modify: `agent_app/models.py:261-269`
- Create: `agent_app/migrations/0020_whatsappsession_pairing_statuses.py`
- Modify: `agent_app/whatsapp_views.py:136-211, 313-359, 808-880`
- Modify: `agent_app/urls.py:176-189`
- Test: `agent_app/tests_whatsapp.py:321-362`

**Interfaces:**
- Consumes: Node webhook olayları `pairing_retry`, `pairing_failed`, `connected`, `logged_out`; Node'un okuduğu `GET /api/whatsapp/service-config/<user_id>/`.
- Produces: `WhatsAppStatusView._build_payload(session, service_data=None) -> dict` (mevcut iki stale testin kullandığı `_payload` yerine); status yanıtı `pairingError`, `retryAttempt`, `nextRetryAt`, `deadlineAt`, `autoReconnect` içerir.

- [ ] **Step 1: Write the failing test**

`tests_whatsapp.py`: (a) `WhatsAppStatusPayloadTests` iki testini `_payload` yerine `_build_payload` ile çalışacak şekilde güncelle ve `message`/identity beklentilerini koru; (b) webhook `pairing_retry` sonrası `session.status == 'pairing_retry'`, `session_data['retry_attempt'] == 1`; (c) webhook `pairing_failed` sonrası `status == 'pairing_failed'`, `session_data['pairing_error']` dolu; (d) `GET /api/whatsapp/service-config/<id>/` Bearer token ile 200 ve `auto_reconnect: true`, tokensız 401.

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test agent_app.tests_whatsapp`
Expected: FAIL — `_build_payload` yok, yeni webhook olayları ve route yok.

- [ ] **Step 3: Implement Django değişiklikleri**

`STATUS_CHOICES` içine `pairing_code`, `pairing_retry`, `pairing_failed` ekle; `makemigrations` ile 0020 oluştur (veya elle aynı içerik). `WhatsAppStatusView` içinde tek bir `_build_payload` yardımcısı çıkar; servis yanıtı ve local fallback aynı sözlüğü üretsin; hata mesajı üretiminde `_is_placeholder_name` kullanılmasın, `auth_failed` için 'bağlantısı koptu' ifadesi korunsun. Webhook'a `pairing_retry` / `pairing_failed` dallarını ekle. `WhatsAppServiceConfigView` sınıfını `get_whatsapp_service_headers()` ile aynı token kuralını kullanarak ekle ve `urls.py`'e `api/whatsapp/service-config/<int:user_id>/` route'unu bağla.

- [ ] **Step 4: Run test to verify it passes**

Run: `python manage.py test agent_app.tests_whatsapp`
Expected: PASS (mevcut testler dahil).

- [ ] **Step 5: Commit**

`git add agent_app/models.py agent_app/migrations/0020_whatsappsession_pairing_statuses.py agent_app/whatsapp_views.py agent_app/urls.py agent_app/tests_whatsapp.py && git commit -m "feat: expose pairing retry state and service config to WhatsApp service"`

---

### Task 5: Arayüzde geri sayım, retry durumu ve net hata

**Files:**
- Modify: `agent_app/templates/agent_app/whatsapp_connect.html:34-38, 82-96, 163-168, 213-304, 341-345`
- Test: `agent_app/tests_whatsapp.py` (template assertion)

**Interfaces:**
- Consumes: `GET /api/whatsapp/status/` yanıtındaki `pairingError`, `retryAttempt`, `nextRetryAt`, `deadlineAt`; `POST /api/whatsapp/pair/` 202/500 yanıtları.
- Produces: `#wa-pair-progress` (deneme sayısı + kalan süre), `#wa-pair-countdown` (kod geçerlilik süresi), `wa-expired` durum mesajı.

- [ ] **Step 1: Write the failing test**

`tests_whatsapp.py` içinde template testi: `whatsapp_connect.html` içeriğinde `wa-pair-progress`, `wa-pair-countdown` ve `AbortController` dizgeleri geçiyor.

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test agent_app.tests_whatsapp.WhatsAppConnectTemplateTests`
Expected: FAIL — elemanlar henüz yok.

- [ ] **Step 3: Implement arayüz değişiklikleri**

`labels` sözlüğüne `pairing_retry`, `pairing_failed`, `wa-expired` ekle. `poll()` içinde `pairing_retry` veya `retryAttempt` varsa `#wa-pair-progress` alanında "N. deneme, X sn içinde yeniden..." göster; `pairing_failed` / `pairingError` varsa kodu gizle ve okunabilir hata mesajını `#wa-error` içine yaz, polling'i durdur. `deadlineAt` varsa `#wa-pair-countdown` alanında kalan saniyeyi güncelle, süre dolunca "Kodun süresi doldu, tekrar dene." mesajı ver ve kodu temizle. `getPairingCode` içinde `AbortController` ile 25 sn istek timeout'u; 202 + `retrying:true` yanıtında butonu serbest bırakıp polling'e devam et; 500 yanıtında `reasonName`/`error` göster. `wa-refresh-qr` click handler'ını `() => loadQR(true)` olarak düzelt.

- [ ] **Step 4: Run test to verify it passes**

Run: `python manage.py test agent_app.tests_whatsapp`
Expected: PASS.

- [ ] **Step 5: Commit**

`git add agent_app/templates/agent_app/whatsapp_connect.html agent_app/tests_whatsapp.py && git commit -m "feat: show pairing countdown and retry progress in connect UI"`

---

### Task 6: Yapılandırma ve dokümantasyon

**Files:**
- Modify: `whatsapp_service/.env.example`, `.env.example`, `whatsapp_service/package.json`
- Create: `docs/whatsapp-pairing-resilience.md`

**Interfaces:**
- Consumes: Task 1-3'te tanımlanan env anahtarları.

- [ ] **Step 1: Write the failing test**

Node testi: `require('../package.json').scripts.test === 'node --test'` doğrulaması `whatsapp_service/test/config.test.js` içinde.

- [ ] **Step 2: Run test to verify it fails**

Run: `cd whatsapp_service && node --test test/config.test.js`
Expected: FAIL — `test` scripti yok.

- [ ] **Step 3: Implement config değişiklikleri**

`whatsapp_service/.env.example` içine `WHATSAPP_SERVICE_TOKEN`, `WHATSAPP_BROWSER_OS`, `WHATSAPP_LOG_LEVEL`, `WHATSAPP_SESSION_ENCRYPTION_KEY` (yorumlu, örnek), `PAIR_MAX_ATTEMPTS`, `PAIR_CODE_TTL_MS`; kök `.env.example` içine `WHATSAPP_SESSION_ENCRYPTION_KEY` açıklaması; `package.json` scripts.test = `node --test`; dokümanda oturum dizini, şifreleme anahtarı üretimi (`openssl rand -hex 32`), retry sınırları ve telefon tarafı adımın otomatikleştirilemeyeceği notu.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd whatsapp_service && node --test` ve `python manage.py test agent_app.tests_whatsapp`
Expected: PASS.

- [ ] **Step 5: Commit**

`git add whatsapp_service/.env.example .env.example whatsapp_service/package.json docs/whatsapp-pairing-resilience.md whatsapp_service/test/config.test.js && git commit -m "docs: document pairing resilience configuration and test script"`
