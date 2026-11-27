# WhatsApp Otomatik Geçmiş Doldurma Tasarımı

Tarih: 2026-11-27

## Amaç

WhatsApp bağlantısı açıldığında kullanıcı hiçbir düğmeye basmadan, sohbetlerin tüm eski mesajlarını telefondan çekip Django'ya yazmak.

## Neden

Telefon `syncType: 3` (RECENT) gönderiyor; macOS Desktop profiliyle bile ilk açılışta tüm mesajlar gelmiyor. Kullanıcı ⏳ düğmesiyle tek sohbet için on-demand isteğin çalıştığını gördü. Bu isteğin otomatik, tur bazlı ve chunk'larla tüm sohbetlere uygulanması istendi.

## Hedefler

- Bağlantı açılınca otomatik başlar.
- Her sohbet için **100'er mesajlık** chunk'lar istenir.
- Tur bazlı çalışır: tur 1'de tüm sohbetlerin ilk 100'ü, tur 2'de bir sonraki 100'ü, ... alınır.
- Yeni mesaj gelmeyen sohbet "tamamlandı" sayılır; diğer sohbetler devam eder.
- İlerleme `cache.json`'a yazılır; restart kaldığı yerden devam eder.
- ⏳ düğmesi arayüzden kaldırılır; API uyumluluk için kalır.

## Hedef dışı

- Tam `FULL` sync zorlamak / yeniden eşleştirme.
- Mesajı hiç bulunmayan sohbetleri on-demand çekmek (en eski mesaj anahtarı olmadan mümkün değil).
- Django cron'u; Node soketi olmadan istek yapılamaz.

## Kısıtlar

- Node 18+, Baileys 6.7.24.
- `fetchMessageHistory(count, key, timestamp)` yalnızca verilen en eski mesajdan önceki mesajları ister.
- İstekler arası ~3 sn gecikme; WhatsApp rate-limit'e girilmemeli.
- Yeni mesajlar mevcut `messaging-history.set` → `history_messages` webhook yoluyla Django'ya yazılır.

## Yaklaşımlar

1. **FULL sync zorla:** Reddedildi. Telefon yine RECENT gönderiyor; yeni eşleştirme riski var.
2. **Otomatik tur bazlı on-demand (seçildi):** Mevcut çalışan düğme mantığı genelleştirilir; 100'lük chunk'larla tüm sohbetler taranır.
3. **Django cron:** Reddedildi. Node soketi olmadan istek atılamaz.

## Tasarım

- `src/history-backfill.js`: saf durum yardımcıları ve `runHistoryBackfill()` runner'ı.
  - Sabitler: `CHUNK_SIZE = 100`, `CHUNK_DELAY_MS = 3000`, `HISTORY_WAIT_MS = 12000`, `MAX_ROUNDS = 200`, `BACKFILL_TTL_MS = 86400000`.
  - Durum: `{ chats: { [jid]: { attempts, lastAdded, exhausted, lastRequestedAt } }, rounds, completedAt, updatedAt }`.
  - `pendingChats(cache, state)`: mesajı olan ve exhausted olmayan sohbetleri döner.
  - `runHistoryBackfill({ sock, cache, state, buildRequest, waitForHistory, delay, isActive, onStateChange, diag })`.
- `src/index.js`:
  - `messaging-history.set` işleyicisinde yeni mesajları sohbete göre sayıp bekleyen chunk waiter'larını çözer.
  - `connection === 'open'` sonrası `historyBackfill` yoksa/TTL dolmuşsa runner'ı tetikler; generation/soket kontrolü yapar.
  - Cache save/load alanına `historyBackfill` eklenir.
  - Restart sırasında cache'deki tüm mesajlar Django'ya yeniden basılır (WAL temizliğinde düşen kayıtlar geri gelir).
- `agent_app/templates/agent_app/whatsapp.html`: ⏳ butonu ve click handler'ı kaldırılır.
- Testler: saf yardımcılar ve runner için fake sock/wait/delay ile tur sırası, 0 yeni mesajda durma, exhausted atlama, iptal kontrolü.

## Başarı ölçütü

Node testleri geçer; servis yeniden başladıktan sonra Django'da mesaj sayısı Node cache'deki mesaj sayısına yaklaşır ve ilerleme diag olaylarında görünür; arayüzde ⏳ butonu kalmaz.
