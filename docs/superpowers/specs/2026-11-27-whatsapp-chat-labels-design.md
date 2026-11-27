# Design: WhatsApp sohbet etiketleri (kayıtlı olmayan numara + tam grup adı)

## Intent / why
Kullanıcı sohbet listesinde 243 sohbetin “Grup” veya “Kayıtlı olmayan kişi · …” gibi
placeholder etiketlerle göründüğünü bildirdi. İstediği şey: kayıtlı olmayan kişilerde
**gerçek telefon numarası**, gruplarda/kanallarda **tam konu adı** görünsün. Bu bilgiler
telefonda/kişi defterinde zaten mevcut; kullanıcı elle isimlendirme yapmak veya yeniden
eşleştirme yapmak istemiyor.

## Goals
- Node `/api/chats`, `/api/search`, Django `WhatsAppChat` kayıtları ve arayüz aynı
  okunabilir etiketleri kullansın.
- `@lid` (kayıtlı olmayan) sohbetlerde mümkünse `contacts` kaydındaki gerçek `jid`/`number`
  gösterilsin; eşleşme yoksa eldeki LID rakamları gösterilsin.
- `@g.us` / `@newsletter` sohbetlerde `contactBook.chatNames` veya `groupMetadata()` /
  `newsletterMetadata()` ile alınan tam konu gösterilsin; “Grup” placeholder’ı kalmasın.
- Kullanıcının elle verdiği özel adlar (`customNames`) ve telefon defterindeki kayıtlı
  adlar her zaman öncelikli kalsın.

## Non-goals / anti-goals
- Yeniden pairing/QR akışı tetiklenmeyecek.
- Django tarafında ikinci bir isim çözümleyici katmanı kurulmayacak.
- Kullanıcıdan 243 sohbet için manuel isim girişi istenmeyecek.

## Constraints
- Baileys 6.x’te `sock.contacts` yok; kişiler `contacts.upsert/update` ve
  `messaging-history.set` ile gelir. Grup konuları `chats.*`, `groups.*` veya metadata
  çağrısıyla gelir.
- Cache `whatsapp_service/sessions/user_<id>/cache.json` dosyasında kalıcıdır; Django
  veritabanı Node `/api/chats` yanıtıyla senkronize olur.
- Metadata çağrıları ağ/izne bağlı olarak başarısız olabilir; negatif cache (10 dk) var.

## Approaches
1. **Node etiket katmanı (seçildi):** `contact-book.js` içinde LID→numara çözümü ve
   grup/kanal konusu önceliği tek yerde yapılır; `index.js` eksik grup konularını
   arka planda partiler halinde doldurur; Django mevcut sohbet senkronu ile güncellenir.
   Trade-off: Node servisinin yeniden başlatılması gerekir, ama tek kaynak ve kalıcıdır.
2. **Django/template dönüşümü:** DB’deki placeholder isimler okunurken dönüştürülür,
   grup adları ayrı bir API ile çekilir. Trade-off: aynı mantık iki yerde, ek API trafiği,
   Node cache’i ile DB arasında tutarsızlık riski. Reddedildi.
3. **Manuel nickname:** Mevcut endpoint ile elle isimlendirme. Trade-off: kullanıcının
   istemediği iş yükü. Reddedildi.

## Chosen design (user handed the how; these are my calls)
- `readableChatLabel()` artık `@lid` için sadece çözümlenmiş numarayı (veya LID rakamlarını),
  `@c.us` için sadece rakamları, grup/kanal için bilinen tam konuyu döndürür. Kayıtlı ad
  varsa zaten `resolveDisplay()` tarafından kullanılır, bu yalnızca fallback etiketidir.
- Yeni saf helper: `resolvePersonLabel(cache, jid, current)` — LID kaydının `jid`/`number`
  alanından gerçek telefonu seçer; bulunamazsa digits(jid).
- `fillMissingChatNames()` 25 sohbetlik kapıyı kaldırır; eksik konuları 5’erli partilerle
  çeker, cache’e yazar ve bağlantı kurulduktan sonra arka planda bir kez çalışır.
  Başarısız metadata çağrıları mevcut 10 dk negatif cache ile sınırlanır.
- Django tarafında kod değişikliği yok; mevcut `/api/whatsapp/chats/` senkronu Node’dan
  yeni etiketleri alır. Dağıtımdan sonra bir kez senkron tetiklenir.

## Left to builder
- TDD: helper ve etiket davranışları için Node testleri; Django testleri mevcut API
  uyumluluğunu doğrular.
- Canlı doğrulama: Node servisini bir kez yeniden başlat, `/api/chats` üzerinden
  “Grup”/“Kayıtlı olmayan” sayısını ölç, Django sayaçlarını kontrol et.
- Commit; yeniden eşleştirme yok.
