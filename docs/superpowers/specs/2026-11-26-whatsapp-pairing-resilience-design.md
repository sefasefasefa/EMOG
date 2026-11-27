# WhatsApp Pairing Resilience — Design

## Intent

Pairing kodu ekranında sonsuz bekleyip Django'nun 40 sn timeout'una düşmesini engellemek. Sistem bozuk oturumu otomatik temizleyip kodu doğru sırada istemeli, kopma sebebini net loglamalı ve kullanıcı başına ayrı oturumları korumalı.

## Goals

- Soket gerçekten hazır olmadan `requestPairingCode` çağrılmaz.
- Kod isteği 15 sn içinde sonuçlanır; takılırsa oturum temizlenir ve en fazla 3 denemeyle arka planda yeniden kod üretilir.
- `lastDisconnect` durum kodu loglanır ve arayüzde okunabilir sebep gösterilir.
- Her Django kullanıcısının oturumu ayrı dizinde, erişimi kısıtlı ve isteğe bağlı şifreli olur.
- Arayüzde geri sayım, retry durumu ve net hata mesajı olur.

## Non-goals

- Telefondaki Bağlı Cihazlar ekranını otomatik açmak (sunucudan yapılamaz).
- Baileys sürüm yükseltmek veya mevcut mesaj/geçmiş cache formatını değiştirmek.
- Sınırsız retry (WhatsApp geçici engel riski).

## Constraints

- Node 18+, Baileys 6.7.24 (`useMultiFileAuthState(folder)` — takılabilir fs yok; şifreleme aynı arayüzle özel state yazarak yapılır).
- Django `WhatsAppSession` modeli ve mevcut endpoint isimleri korunur; yeni durumlar migrasyonsuz eklenemez.
- Kullanıcı oturum dosyaları log/webhook/response içinde asla görünmez.

## Approaches

1. **Kontrollü self-healing (seçildi):** soket hazırlığı bekleme + 15 sn kod timeout'u + otomatik temizleme + en fazla 2 yeniden deneme + webhook bildirimi. Engelle riski sınırlı, kullanıcı müdahalesi minimum.
2. **Teşhis odaklı:** aynı zamanlama düzeltmesi ama otomatik yeniden deneme yok; kullanıcı butona basar. Daha güvenli ama daha az otomatik.
3. **Tam arka plan kuyruğu:** kalıcı job kuyruğu ve bildirimler. En otomatik, en karmaşık, engel riski yüksek.

Kullanıcı "hepsini yap" dediği için 1 temel alındı; 2'nin şeffaf hata mesajları ve 3'ün arka plan yeniden deneme mekanizması sınırlı biçimde dahil edildi.

## Decisions

- Env anahtarı: `WHATSAPP_SESSION_ENCRYPTION_KEY` (32 bayt hex/base64). Yoksa Baileys'in düz dosya state'i kullanılır, dizin/file izinleri kısıtlanır. Eski düz metin dosyalar anahtar varken de okunur (migrasyon).
- Django → Node yönü için `GET /api/whatsapp/service-config/<user_id>/` (Bearer token) eklendi; `auto_reconnect` bayrağı 60 sn cache ile okunur, erişilemezse `true` varsayılır.
- Pairing başarısızlığında ilk yanıt HTTP 202 `{retrying:true}` olur; son deneme başarısızsa 500 ve sebep kodu döner.
- Kod TTL'si 120 sn; arayüz geri sayımı bu değeri kullanır.

## Open to builder

- Windows'ta `chmod` best-effort'tur; izin testleri platforma göre atlanır.
- Frontend geri sayımı DOM üzerinde test edilir; tarayıcı== etkileşim testi eklenmez.
