const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  CHUNK_SIZE,
  CHUNK_DELAY_MS,
  HISTORY_WAIT_MS,
  MAX_ROUNDS,
  BACKFILL_TTL_MS,
  createBackfillState,
  pendingChats,
  markChunk,
  markExhausted,
  markCompleted,
  isExpired,
  runHistoryBackfill,
} = require('../src/history-backfill.js');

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

test('backfill constants keep 100-message chunks and slow pacing', () => {
  assert.equal(CHUNK_SIZE, 100);
  assert.equal(CHUNK_DELAY_MS, 3000);
  assert.equal(HISTORY_WAIT_MS, 12000);
  assert.equal(MAX_ROUNDS, 200);
});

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
  assert.equal(result.messages, 300);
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
