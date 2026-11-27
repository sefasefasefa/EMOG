# WhatsApp Otomatik Geçmiş Doldurma Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bağlantı açılınca tüm sohbetlerin eski mesajlarını 100'lük chunk'larla, tur bazlı, otomatik çekip Django'ya yazmak ve ⏳ düğmesini kaldırmak.

**Architecture:** Saf bir `history-backfill.js` durumu/runner'ı chunk sırasını yönetir; `index.js` soket olaylarını waiter'lara bağlar ve ilerlemeyi cache'e yazar. Yeni mesajlar mevcut `history_messages` webhook'uyla Django'ya gider.

**Tech Stack:** Node 18+, CommonJS, Baileys 6.7.24, `node:test`, Django 5.

**Spec:** `docs/superpowers/specs/2026-11-27-whatsapp-history-backfill-design.md`

## Global Constraints

- `CHUNK_SIZE = 100`, `CHUNK_DELAY_MS = 3000`, `HISTORY_WAIT_MS = 12000`, `MAX_ROUNDS = 200`, `BACKFILL_TTL_MS = 86400000`.
- İstekler tek soket üzerinden, seri ve generation kontrolüyle yapılır.
- 0 yeni mesaj gelen sohbet exhausted işaretlenir.
- ⏳ butonu kaldırılır; `/api/whatsapp/history/` API'si korunur.

## Review Focus

- İlk turda tüm sohbetlerin ilk 100'ü isteniyor mu? → `runHistoryBackfill` tur testi.
- 0 yeni mesaj gelen sohbet bir sonraki turda atlanıyor mu? → exhausted testi.
- Restart'ta kaldığı yerden devam ediyor mu? → `createBackfillState(saved)` testi.
- Bağlantı koparsa döngü duruyor mu? → `isActive` iptal testi.
- Cache'de mesajı olmayan sohbet atlanıyor mu? → `pendingChats` testi.

---

### Task 1: Saf backfill durumu ve yardımcıları

**Files:**
- Create: `whatsapp_service/src/history-backfill.js`
- Test: `whatsapp_service/test/history-backfill.test.js`

**Interfaces:**
- Produces: `CHUNK_SIZE`, `CHUNK_DELAY_MS`, `HISTORY_WAIT_MS`, `MAX_ROUNDS`, `BACKFILL_TTL_MS`, `createBackfillState(saved = null)`, `pendingChats(cache, state)`, `markChunk(state, chatJid, added, now = Date.now())`, `markExhausted(state, chatJid, now = Date.now())`, `markCompleted(state, now = Date.now())`, `isExpired(state, now = Date.now())`.

- [ ] **Step 1: Failing test yaz**

```js
test('createBackfillState starts empty and restores saved progress', () => {
  const fresh = createBackfillState();
  assert.deepEqual(fresh, { chats: {}, rounds: 0, completedAt: null, updatedAt: null });
  assert.deepEqual(createBackfillState(fresh).chats, {});
});

test('pendingChats only returns chats with messages that are not exhausted', () => {
  const cache = {
    chats: new Map([['a', { id: 'a' }], ['b', { id: 'b' }]]),
    messages: new Map([
      ['m1', { id: 'm1', chat: { id: 'a' }, timestamp: 2 }],
      ['m2', { id: 'm2', chat: { id: 'b' }, timestamp: 1 }],
    ]),
  };
  const state = createBackfillState({ chats: { b: { exhausted: true } } });
  assert.deepEqual(pendingChats(cache, state), ['a']);
});

test('markChunk records attempts and lastAdded; markExhausted and markCompleted finish', () => {
  let state = createBackfillState();
  state = markChunk(state, 'a', 42, 1000);
  assert.deepEqual(state.chats.a, {
    attempts: 1, lastAdded: 42, exhausted: false, lastRequestedAt: 1000,
  });
  state = markExhausted(state, 'a', 2000);
  assert.equal(state.chats.a.exhausted, true);
  state = markCompleted(state, 3000);
  assert.equal(state.completedAt, 3000);
  assert.equal(isExpired(state, 3000), false);
  assert.equal(isExpired(state, 3000 + BACKFILL_TTL_MS), true);
});
```

- [ ] **Step 2: Testin failing olduğunu doğrula**

Run: `cd whatsapp_service && npm test -- --test-name-pattern="backfill|pendingChats|markChunk"`
Expected: FAIL (modül yok).

- [ ] **Step 3: `src/history-backfill.js` uygula**

Saf yardımcılar; `saved.chats` kopyalanır, bilinmeyen alanlar atılır.

- [ ] **Step 4: Testleri geçir**

Run: `cd whatsapp_service && npm test`
Expected: PASS (mevcut testler de dahil).

- [ ] **Step 5: Commit**

`git add whatsapp_service/src/history-backfill.js whatsapp_service/test/history-backfill.test.js && git commit -m "test: add history backfill state helpers"`

### Task 2: Runner ve chunk waiter'ları

**Files:**
- Modify: `whatsapp_service/src/history-backfill.js`
- Test: `whatsapp_service/test/history-backfill.test.js`
- Modify: `whatsapp_service/src/index.js`

**Interfaces:**
- Consumes: Task 1 helper'ları.
- Produces: `runHistoryBackfill({ sock, cache, state, buildRequest, waitForHistory, delay, isActive, onStateChange, diag })` → `Promise<{ rounds, chunks, messages, aborted }>`; `attachHistoryWaiters(userId)` benzeri index-internal waiter yönetimi.

- [ ] **Step 1: Runner testlerini yaz**

```js
test('runHistoryBackfill walks rounds and stops exhausted chats', async () => {
  const cache = {
    chats: new Map([['a', { id: 'a' }], ['b', { id: 'b' }]]),
    messages: new Map([
      ['a1', { id: 'a1', chat: { id: 'a' }, timestamp: 10 }],
      ['b1', { id: 'b1', chat: { id: 'b' }, timestamp: 10 }],
    ]),
  };
  const calls = [];
  const addedByJid = { a: [100, 100, 0], b: [100, 0] };
  const sock = { fetchMessageHistory: async (count, key, ts) => {
    calls.push({ count, jid: key.remoteJid, ts });
  } };
  const state = createBackfillState();
  const result = await runHistoryBackfill({
    sock, cache, state,
    buildRequest: (jid) => ({
      count: CHUNK_SIZE,
      key: { remoteJid: jid, id: `${jid}-cursor`, fromMe: false },
      timestamp: 10,
    }),
    waitForHistory: async (jid) => (addedByJid[jid].shift() ?? 0),
    delay: async () => {},
    isActive: () => true,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(calls.length, 5);
  assert.deepEqual(calls.slice(0, 2).map(c => c.jid), ['a', 'b']);
  assert.equal(calls[0].count, 100);
  assert.equal(state.chats.b.exhausted, true);
  assert.equal(result.messages, 400);
});

test('runHistoryBackfill stops when isActive returns false', async () => {
  let n = 0;
  const cache = {
    chats: new Map([['a', { id: 'a' }]]),
    messages: new Map([['m', { id: 'm', chat: { id: 'a' }, timestamp: 1 }]]),
  };
  const result = await runHistoryBackfill({
    sock: { fetchMessageHistory: async () => { n += 1; } },
    cache,
    state: createBackfillState(),
    buildRequest: (jid) => ({ count: 100, key: { remoteJid: jid, id: 'm', fromMe: false }, timestamp: 1 }),
    waitForHistory: async () => 100,
    delay: async () => {},
    isActive: () => n < 1,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(n, 1);
  assert.equal(result.aborted, true);
});
```

- [ ] **Step 2: Testlerin failing olduğunu doğrula**

Run: `cd whatsapp_service && npm test -- --test-name-pattern="runHistoryBackfill"`
Expected: FAIL (fonksiyon yok).

- [ ] **Step 3: Runner'ı uygula**

Tur dış döngü `MAX_ROUNDS`, iç döngü `pendingChats`; her chunk için önce waiter kur, sonra `fetchMessageHistory`, sonra `await waitForHistory`; `added === 0` → `markExhausted`; her istekten sonra `delay(CHUNK_DELAY_MS)`; `isActive()` false ise `aborted: true` ile dön.

- [ ] **Step 4: Testleri geçir**

Run: `cd whatsapp_service && npm test`
Expected: PASS.

- [ ] **Step 5: Commit**

`git add whatsapp_service/src/history-backfill.js whatsapp_service/test/history-backfill.test.js && git commit -m "feat: add round-robin history backfill runner"`

### Task 3: index.js entegrasyonu ve cache kalıcılığı

**Files:**
- Modify: `whatsapp_service/src/index.js:216-289` (cache save/load), `:635-659` (history handler), `:735-762` (open handler)
- Test: `whatsapp_service/test/pairing.test.js` (mevcut smoke testleri korunur)

**Interfaces:**
- Consumes: `runHistoryBackfill`, `createBackfillState`, `isExpired`, `CHUNK_SIZE` ve diğer sabitler.
- Produces: `userCache().historyBackfill`, `resolveHistoryWaiters(userId, newMessages)`, `startHistoryBackfill(userId, sock, generation)`.

- [ ] **Step 1: Entegrasyon testlerini yaz/güncelle**

`whatsapp_service/test/history-backfill-integration.test.js` içinde:
- `resolveHistoryWaiters` yalnızca ilgili chatJid'nin waiter'ını çözer.
- `createBackfillState(saved)` ile geri yüklenen state `pendingChats`'te exhausted sohbeti atlar.

- [ ] **Step 2: Testlerin failing olduğunu doğrula**

Run: `cd whatsapp_service && npm test -- --test-name-pattern="resolveHistoryWaiters|backfill integration"`
Expected: FAIL.

- [ ] **Step 3: index.js entegrasyonunu uygula**

- Cache save/load: `historyBackfill: cache.historyBackfill || null` / `cache.historyBackfill = createBackfillState(saved.historyBackfill)`.
- `messaging-history.set` içinde `ingestHistoryMessages` sonrası `resolveHistoryWaiters(userId, newMessages)` çağrısı.
- `connection === 'open'` içinde, history push ve chat resync sonrası `startHistoryBackfill` zamanlayıcısı: `setTimeout(..., 12000)`; `isActive` generation + `clients.get(userId).status === 'connected'` + soket aynı.
- `buildRequest`: `buildHistoryRequest({ chatJid, count: CHUNK_SIZE, oldestMsgId: oldest.id, oldestMsgTimestamp: oldest.timestamp, oldestMsgFromMe: Boolean(oldest.fromMe) })`.
- `waitForHistory`: 12 sn timeout, 0 döner; waiter Map'i userId → chatJid.
- `diag`: `history_backfill_start`, `history_backfill_chunk`, `history_backfill_done`, `history_backfill_error`.

- [ ] **Step 4: Testleri geçir**

Run: `cd whatsapp_service && npm test`
Expected: PASS (76+ test).

- [ ] **Step 5: Commit**

`git add whatsapp_service/src/index.js whatsapp_service/test/history-backfill-integration.test.js && git commit -m "feat: auto backfill full history on connect"`

### Task 4: Arayüzden ⏳ düğmesini kaldır ve doğrula

**Files:**
- Modify: `agent_app/templates/agent_app/whatsapp.html:124`, `:343-372`
- Test: `agent_app/tests_whatsapp.py`

**Interfaces:**
- Consumes: mevcut `/api/whatsapp/history/` endpoint'i korunur.

- [ ] **Step 1: Django testini yaz**

`btn-load-history` HTML'de bulunmadığını ve `POST /api/whatsapp/history/` endpoint'inin hâlâ 200 döndüğünü doğrula.

- [ ] **Step 2: Testin failing olduğunu doğrula**

Run: `python manage.py test agent_app.tests_whatsapp --verbosity 1`
Expected: FAIL (buton hâlâ var).

- [ ] **Step 3: Buton ve handler'ı kaldır**

- [ ] **Step 4: Testleri geçir**

Run: `python manage.py test agent_app.tests_whatsapp --verbosity 1`
Expected: PASS.

- [ ] **Step 5: Commit**

`git add agent_app/templates/agent_app/whatsapp.html agent_app/tests_whatsapp.py && git commit -m "ui: remove manual history button in favor of auto backfill"`

### Task 5: Canlı doğrulama ve Django veri onarımı

**Files:** Yok (operasyonel)

- [ ] **Step 1: Node servisini yeniden başlat**

Patch log'da `applied:true` ve `/health` 200 olmalı.

- [ ] **Step 2: Otomatik backfill'i doğrula**

`/api/diagnostics/:userId?limit=200` içinde `history_backfill_start` ve `history_backfill_chunk` olayları; 100'lük chunk istekleri görülmeli.

- [ ] **Step 3: Django mesaj sayısını doğrula**

Restart sırasında cache'deki tüm mesajlar yeniden basılır; `WhatsAppMessage.objects.filter(session=...).count()` Node cache mesaj sayısına yaklaşmalı.

- [ ] **Step 4: Nihai commit/temizlik**

`git status --short` temiz olmalı; gerekirse docs commit'lerini de dahil et.
