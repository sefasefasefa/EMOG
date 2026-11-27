# WhatsApp Chat Labels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** WhatsApp sohbet listesinde kayıtlı olmayan kişilerin gerçek telefon numarası, grupların/kanalların tam adı görünsün; “Grup” ve “Kayıtlı olmayan kişi · …” placeholder’ları kalmasın.

**Architecture:** Etiket çözümü tek yerde, `whatsapp_service/src/contact-book.js` içinde yapılır. `index.js` eksik grup/kanal konularını arka planda partiler halinde doldurur ve cache’e yazar. Django kodu değişmez; mevcut `/api/whatsapp/chats/` senkronu yeni etiketleri veritabanına taşır.

**Tech Stack:** Node 20+ (`node:test`), Baileys 6.x, Django 5.x ORM.

**Spec:** `docs/superpowers/specs/2026-11-27-whatsapp-chat-labels-design.md`

## Global Constraints

- Yeniden pairing/QR başlatılmaz; mevcut `user_<id>` oturumu korunur.
- Kayıtlı telefon defteri adları ve kullanıcının `customNames` özel adları her zaman önceliklidir.
- `db.sqlite3-shm` / `db.sqlite3-wal` dosyaları Django ayakta iken silinmez.
- Her görev kendi test döngüsüyle biter ve ayrı commit edilir.

## Review Focus

- LID kaydının `jid`/`number` alanında gerçek telefon varken etiket LID rakamlarını göstermemeli — Task 1 testi: LID→`$realNumber` beklentisi.
- LID eşleşmesi olmayan kişide etiket boş kalmamalı / “Kayıtlı olmayan kişi” yazmamalı — Task 1 testi: digits(jid) beklentisi.
- Kayıtlı ad veya özel ad varken fallback numara etiketi adı ezmemeli — Task 1 testi: saved name beklentisi.
- Grup konusu cache’de varken veya metadata’dan gelirken “Grup” placeholder’ı görünmemeli — Task 1 ve Task 2 testleri: tam konu beklentisi.
- Metadata çağrısı başarısız olduğunda etiket “Grup” olmamalı, JID rakamlarına düşmeli — Task 1 testi: digits(jid) beklentisi; Task 2 testi: negatif cache korunması.
- Mevcut Django DB’sindeki placeholder isimler yeniden senkronla güncellenmeli — Task 3 canlı doğrulama: `/api/whatsapp/chats/` sonrası sayaçlar.

---

### Task 1: Numara ve konu öncelikli etiketler

**Files:**
- Modify: `whatsapp_service/src/contact-book.js`
- Modify: `whatsapp_service/test/contact-book.test.js`

**Interfaces:**
- Consumes: `ContactBook.get(jid)`, `resolveDisplay(jid, current)`, `getChatName(jid)`, `isUsableSubject(name, jid)`, `digits(value)` — hepsi bu dosyada mevcut.
- Produces: `resolvePersonLabel(cache, jid, current) -> string` (dışa aktarılır); `readableChatLabel(jid, value)` değişen davranışı: `@lid` → çözümlenmiş numara veya digits(jid), `@c.us`/diğer → digits(value), `@g.us`/`@newsletter` → `cache.contactBook.getChatName(jid)` (kullanılabilirse) aksi halde digits(jid).

- [x] **Step 1: Write the failing test**

`whatsapp_service/test/contact-book.test.js` içinde `numeric-only chat names get a readable label` testini yeni beklentilerle güncelle ve şu yeni testi ekle:

```javascript
test('LID chats show the real phone number when the contact book has one', () => {
  const cache = makeCache();
  cache.contactBook.upsertAll([{
    id: '93815155236982@lid',
    jid: '905462020302@s.whatsapp.net',
    number: '905462020302',
  }]);
  assert.equal(
    resolveChatDisplay(cache, '93815155236982@lid', '93815155236982'),
    '905462020302',
  );
  assert.equal(
    resolveChatDisplay(cache, '777000@lid', '777000'),
    '777000',
  );
});
```

Aynı dosyada `numeric-only chat names get a readable label` beklentilerini şu şekilde değiştir: LID → `'109307035156543'`, grup → `'999'`, kanal → `'888'`, `resolveSenderName(...)` → `'232422272700658'`. `readableChatLabel('x@y.com', 'Ahmet')` → `'Ahmet'` kalır. Kayıtlı adın kazandığını doğrulayan mevcut testler (`resolveDisplayName /api chats helper prefers saved contact name`, `resolveSenderName uses saved contact name for group participants`) değişmez.

- [x] **Step 2: Run test to verify it fails**

Run: `cd whatsapp_service && npm test -- --test-name-pattern="LID chats|numeric-only"`
Expected: FAIL — yeni etiketler yerine hâlâ “Kayıtlı olmayan kişi · …”, “Grup”, “Kanal” dönüyor.

- [x] **Step 3: Implement the label helpers**

`contact-book.js` içinde:
- `resolvePersonLabel(cache, jid, current)`: önce `cache.contactBook.get(jid)` kaydının `jid`/`number` alanından gerçek telefonu (`digits`) al; yoksa `resolveDisplay(cache, jid, current)` sonucunu, o da placeholder ise `digits(jid)` döndür.
- `readableChatLabel(jid, value)` imzasını koru; sayısal olmayan `value` doğrudan dönsün. Sayısal `value` için: grup/kanal JID’sinde `cache` erişimi yoksa `digits(jid)`, `@lid` için `digits(value)`, diğer durumda `digits(value)` döndür. `resolveChatDisplay(cache, jid, current)` grup/kanal için önce `isUsableSubject(getChatName(jid))` sonucunu, yoksa `readableChatLabel(jid, ...)`, kişiler için `resolvePersonLabel(cache, jid, current)` sonucunu kullansın.
- `resolveSenderName` kişi fallback’inde `resolvePersonLabel` üzerinden numarayı göstersin; kayıtlı ad/pushname önceliği korunsun.
- Yeni helper’ı `module.exports`’a ekle.

- [x] **Step 4: Run tests to verify they pass**

Run: `cd whatsapp_service && npm test`
Expected: PASS, 90+ test, 0 fail.

- [x] **Step 5: Commit**

```bash
git add whatsapp_service/src/contact-book.js whatsapp_service/test/contact-book.test.js
git commit -m "fix: show phone numbers and group subjects instead of placeholders"
```

---

### Task 2: Tüm eksik grup konularını doldur

**Files:**
- Modify: `whatsapp_service/src/contact-book.js`
- Modify: `whatsapp_service/src/index.js`
- Modify: `whatsapp_service/test/contact-book.test.js`

**Interfaces:**
- Consumes: `isSubjectJid`, `isUsableSubject`, `ensureChatSubject(cache, sock, jid) -> Promise<string>`, `createBackfillState` ile aynı cache yapısı.
- Produces: `missingSubjectChats(cache) -> string[]` (dışa aktarılır); `fillMissingChatNames(userId, sock)` artık 25 sohbetlik sınır olmadan tüm eksik konuları 5’erli partilerle çeker.

- [x] **Step 1: Write the failing test**

`contact-book.test.js` içine ekle:

```javascript
test('missingSubjectChats lists every group without a usable subject', () => {
  const cache = makeCache();
  cache.contactBook.upsertChats([{ id: 'known@g.us', name: 'Bilinen Grup' }]);
  assert.deepEqual(
    missingSubjectChats({
      chats: new Map([
        ['known@g.us', { id: 'known@g.us' }],
        ['unknown@g.us', { id: 'unknown@g.us' }],
        ['channel@newsletter', { id: 'channel@newsletter' }],
        ['person@s.whatsapp.net', { id: 'person@s.whatsapp.net' }],
      ]),
      contactBook: cache.contactBook,
    }),
    ['unknown@g.us', 'channel@newsletter'],
  );
});
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd whatsapp_service && npm test -- --test-name-pattern="missingSubjectChats"`
Expected: FAIL with `missingSubjectChats is not a function`.

- [x] **Step 3: Implement batch filling**

`contact-book.js` içinde `missingSubjectChats(cache)` saf helper’ını ekle: `cache.chats` değerlerinden yalnızca `isSubjectJid(id)` olanları, `isUsableSubject(cache.contactBook.getChatName(id), id)` doğru olmayanları döndür; 25’lik slice yok. Export et.

`index.js` içinde `fillMissingChatNames(userId, sock)`:
- `missingSubjectChats(cache)` sonucunu 5’erli partilerle `Promise.all` ile işle; her parça arasında kısa bir `setTimeout` (100 ms) ver.
- Çekilen ad `cache.contactBook.getChatName(id)` üzerinden `chat.name` alanına yazılsın (mevcut davranış korunur); değişiklik varsa `scheduleCacheSave`.
- `/api/chats` çağrısında çağrılmaya devam etsin; ayrıca `connection === 'open'` içindeki mevcut `BACKFILL_START_DELAY_MS` zamanlayıcısının yanında bir kez arka planda çağrılsın (generation/status kontrolü ile). Ağ hatası `diag(userId, 'chat_subject_fill_failed', 'warn', ...)` ile yumuşakça yakalansın.

- [x] **Step 4: Run tests to verify they pass**

Run: `cd whatsapp_service && node --check src/index.js && npm test`
Expected: PASS, 0 fail.

- [x] **Step 5: Commit**

```bash
git add whatsapp_service/src/contact-book.js whatsapp_service/src/index.js whatsapp_service/test/contact-book.test.js
git commit -m "feat: fetch all missing WhatsApp group subjects"
```

---

### Task 3: Canlı doğrulama ve Django senkronu

**Files:**
- Modify: `docs/superpowers/plans/2026-11-27-whatsapp-chat-labels.md` (checkbox’lar)
- No production code changes expected.

**Interfaces:**
- Consumes: Task 1 etiketleri, Task 2 `fillMissingChatNames`; mevcut `GET /api/whatsapp/chats/`.

- [x] **Step 1: Restart Node once**

Mevcut Node sürecini (`whatsapp_service/src/index.js`, port 3002) bir kez yeniden başlat; WAL/SHM dosyalarına dokunma; yeniden pairing yapma. `logs/whatsapp_service.log` içinde platform patch `applied:true` satırını ve `/health` `status:"ok"` yanıtını doğrula.

- [x] **Step 2: Verify Node labels**

`GET /api/chats/<userId>` yanıtında `name == 'Grup'` ve `name` başlayışı `'Kayıtlı olmayan kişi'` olan sohbet sayısını ölç. Başlangıç değerleri: 102 grup, 141 kayıtlı olmayan. Expected: placeholder sayıları belirgin biçimde azalır; örnek bir LID sohbetinde `905xxxxxxxx` biçiminde numara, örnek bir grupta tam konu görünür.

- [x] **Step 3: Sync Django and verify counts**

Django `manage.py shell` içinden ilgili kullanıcı için `requests.get(f'{WHATSAPP_SERVICE_URL}/api/chats/{user.id}')` + `WhatsAppChatsView._sync_chats`-eşdeğer `update_or_create` döngüsünü çalıştır (veya view’ı `RequestFactory` ile çağır). Ardından `WhatsAppChat` kayıtlarında `name='Grup'` ve `name__startswith='Kayıtlı olmayan'` sayılarını yeniden ölç; mesaj/kişi sayılarının değişmediğini doğrula.

- [x] **Step 4: Run full verification**

Run: `cd whatsapp_service && npm test`
Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_whatsapp --verbosity 0`
Expected: 0 failures in both.

- [x] **Step 5: Commit plan/ledger updates if needed and mark tasks complete**

```bash
git add docs/superpowers/plans/2026-11-27-whatsapp-chat-labels.md docs/superpowers/specs/2026-11-27-whatsapp-chat-labels-design.md
git commit -m "docs: record chat label design and plan"
```
