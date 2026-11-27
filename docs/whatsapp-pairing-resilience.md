# WhatsApp pairing/dayanıklılık

Bu belge, pairing kodu akışının neden takıldığını ve sistemin bunu nasıl otomatik
ele aldığını özetler.

## Oturum düzeni

- Her Django kullanıcısının oturumu yalnızca `whatsapp_service/sessions/user_<user-id>/`
  dizininde tutulur. Servis açılırken bu dizinler geri yüklenir; `logout`/`401`
  durumunda ilgili kullanıcının dizini silinir.
- `userId` yol yapımında doğrulanır (`[A-Za-z0-9_-]{1,64}`); `../` gibi değerler
  reddedilir, böylece bir kullanıcı başkasının oturumuna erişemez.
- `WHATSAPP_SESSION_ENCRYPTION_KEY` (32 bayt hex/base64, örn. `openssl rand -hex 32`)
  tanımlıysa `creds.json` ve pre-key dosyaları AES-256-GCM ile şifrelenir. Anahtar
  yoksa Baileys'in düz dosya deposu kullanılır; dizin 0700, dosyalar 0600 yapılır.
  Anahtar sonradan eklenirse eski düz metin dosyalar okunmaya devam eder.

## Pairing akışı

1. `POST /api/whatsapp/pair/` → Django, numarayı normalize edip Node'a iletir.
2. Node önce kullanıcının oturumunu temizler ve taze bir Baileys soketi açar.
3. `requestPairingCodeWhenReady` soketin websocket'ini bekler (10 sn), ardından
   `requestPairingCode`'u en fazla 15 sn ile sınırlar. Kod üretilirse webhook ile
   Django'ya ve socket.io üzerinden arayüze gönderilir.
4. Kod üretilemezse oturum temizlenir ve otomatik yeniden deneme başlar. Her
   denemede **farklı bir cihaz profili** (Ubuntu/Chrome, Windows/Chrome,
   macOS/Safari, Android/Chrome) ve tamamen taze auth state kullanılır; gecikme
   kademeli artar: 15 sn → 1 dk → 5 dk → 15 dk. Toplam **5 deneme** ile sınırlıdır
   (WhatsApp geçici engelini tetiklememek için). İlk başarısızlık HTTP 202
   `{retrying:true}` döner; son deneme başarısızsa HTTP 500 ve kopma kodu döner.
   Kullanıcı elle yeni bir istek gönderdiğinde sayaç sıfırlanır.
5. Arayüzde 120 sn geri sayım, retry sayacı ve okunabilir hata mesajı gösterilir;
   istek 25 sn'de abort edilir. Telefondaki "Bağlı Cihazlar" ekranını açmak
   sunucudan otomatikleştirilemez; arayüz bu yönlendirmeyi verir.

## Loglar ve geri bağlanma

- `connection.update` kapanma olayında Baileys `DisconnectReason` kodu
  (401 loggedOut, 408 timedOut, 428 connectionClosed, 515 restartRequired)
  sayı ve adıyla loglanır; webhook/arayüzde ham "Connection Closed" yerine
  Türkçe açıklama görünür.
- Django `WhatsAppSession.auto_reconnect` bayrağı Node tarafından
  `GET /api/whatsapp/service-config/<user_id>/` (Bearer servis token'ı) ile 60 sn
  cache'lenerek okunur. `false` ise otomatik yeniden bağlanma planlanmaz.
  Servis erişilemezse eski davranış (true) kullanılır. Token tanımlı değilse
  endpoint 401 döner (fail-closed); Node servisi bu durumda true varsayar.

## Eşleşme sonrası yeniden başlatma (515)

Telefon kodu onayladığında Baileys `isNewLogin` olayıyla `pair-success` alır;
ardından WhatsApp **`515 restartRequired`** kapatması gönderir. Bu bir hata
değildir: kaydedilen creds ile **1,5 sn** içinde yeni soket açılmalıdır. Servis
artık bu kodu `pairing_failure` sanıp oturumu silmez; `pair_success` olayında
pairing durumunu temizler ve 515'te creds'i koruyarak yeniden bağlanır. Bu,
“kod girildi ama cihaz bağlanamadı” şikâyetinin en olası gerçek sebebini düzeltir.

## WhatsApp platform uyumluluğu

Baileys 6.x login node'unda platformu sabit `WEB (14)` olarak bildirir.
WhatsApp sunucuları yeni cihaz kaydında bu değeri reddedebilir ve kod
üretildikten saniyeler sonra `401 Connection Failure` döner
(WhiskeySockets/Baileys issue #2364). Platform yaması pairing sırasında **uygulanmıyor**: MACOS enum'u ile Ubuntu/
Windows tarayıcı profili bildirmek WA'ın cihaz kaydını reddediyordu. Artık
platform WEB, tarayıcı profilleri de Baileys'in gerçek `Browsers.ubuntu()` /
`Browsers.windows()` değerleriyle tutarlı (`22.04.4`, `10.0.22631` vb.).
`WHATSAPP_FORCE_MACOS_PLATFORM=1` isteğe bağlı kalıcı açılış olarak duruyor. Ayrıca
güncel WhatsApp Web sürümü `fetchLatestBaileysVersion()` ile 12 saat cache'lenerek
sokete verilir (`src/wa-version.js`).

## Sohbet geçmişi (tam senkronizasyon)

- `makeWASocket` zaten `syncFullHistory: true` ve `shouldSyncHistoryMessage: () => true`
  ile açılıyor. Geçmiş paketleri `messaging-history.set` olayında gelir; `chats`,
  `contacts` ve `messages` dizileri işlenip `sessions/user_<id>/cache.json` dosyasına
  yazılır. Mesaj sayısı üst sınırı kaldırıldı (RAG için tüm geçmiş saklanır).
- Her paketin `chats/messages/contacts` sayısı, `isLatest` ve `syncType` değeri
  `history_sync` tanılama olayı ve `PAIRING_OUTCOME` yanındaki `historyStats`
  alanıyla izlenir; `GET /api/status/:userId` bu istatistikleri döndürür.
- Çok eski mesajlar için isteğe bağlı çekme: sohbet başlığındaki **⏳** butonu
  `POST /api/whatsapp/history/` → Node `POST /api/history/:userId/:chatJid` →
  `sock.fetchMessageHistory(count, oldestKey, oldestTimestamp)` çağırır. Sonuçlar
  yine `messaging-history.set` ile gelir ve kalıcı cache'e işlenir. İstek
  parametreleri doğrulanır (JID, en eski mesaj ID'si, zaman damgası; count 1–500).

## Oturum sürekliliği

`CSRF_COOKIE_MAX_AGE` artık refresh token ömrüyle (30 gün) aynı; eski
oturumlarda çerez eksikse `RequestBindingMiddleware.process_response` yeni
CSRF çerezini kendiliğinden yazıyor. Böylece `/auth/refresh/` 403 dönmüyor,
“Kod Al” isteği servise ulaşıyor.

## Ek ölçüler

- Pairing soketinde `syncFullHistory` geçici olarak kapatılıyor (kayıtlı olmayan
  cihazdan geçmiş senkronu isteği WA tarafından reddedilebiliyor); bağlantı
  kurulan kalıcı oturumda yeniden açılıyor.
- Pairing soketinde `countryCode` artık numaradan türetiliyor (ör. `90…` → `TR`);
  Baileys'in varsayılan `US` locale'i yerine doğru ülke bildiriliyor.
- Telefon numarasıyla kod akışı **ilk 401'de** (WhatsApp cihaz kaydını reddettiğinde)
  sistem otomatik olarak **QR akışına** geçiyor ve QR kodunu arayüze gönderiyor;
  kullanıcının yeniden butona basması gerekmiyor. Kod yolunu tekrar denemek yerine
  QR tercih ediliyor (OpenWA dokümanında bu durumda QR'ın çalıştığı bildiriliyor).

## Tanılama

Pairing akışının her adımı (istek, oturum temizleme, soket hazırlığı, kod
isteği, `connection.update`, kopma kodu, webhook, retry kararı) kullanıcı başına
bellekte tutulur. Kod/creds/token yazılmaz, telefon numarası maskelenir.

- Her kopma/kod hatasında `PAIRING_OUTCOME` adlı tek satırlık olgu özeti yazılır:
  kod üretiminden/isteden geçen süre (ms), oturum temizliği yapıldı mı, soket
  nesli, kod üretilip üretilmediği, ham kopma kodu/adı, kaynak katman
  (`socket_close` / `pair_failure`) ve yeniden bağlanma planlanıp planlanmadığı.
  Bu satır yorum içermez; hipotez değil yalnızca ölçülmüş bağlam taşır.
- Node: `GET /api/diagnostics/:userId?limit=100`
- Django: `GET /api/whatsapp/diagnostics/` (oturum açık kullanıcı)
- Arayüz: WhatsApp bağlantı sayfasındaki **“Tanılama loglarını göster”** butonu;
  `pairing_failed`/`auth_failed` durumunda panel kendiliğinden açılır.

Sunucu logları: `logs/whatsapp_diag.log`, `logs/whatsapp_diag.err.log`.

## Test

```bash
cd whatsapp_service && npm test
python manage.py test agent_app.tests_whatsapp
```
