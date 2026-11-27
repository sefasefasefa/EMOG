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
  markFailed,
  markCompleted,
  isExpired,
  hasBackfillEvidence,
  runHistoryBackfill,
} = require('../src/history-backfill.js');

test('createBackfillState starts empty and restores saved progress', () => {
  const fresh = createBackfillState();
  assert.deepEqual(fresh, { chats: {}, rounds: 0, completedAt: null, updatedAt: null });
  assert.deepEqual(createBackfillState(fresh).chats, {});
});

test('legacy exhaustion without a confirmed reason is retried', () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' } }]]),
  };
  const legacy = createBackfillState({ chats: { a: { exhausted: true, attempts: 0 } } });
  assert.equal(legacy.chats.a.exhausted, false);
  assert.deepEqual(pendingChats(cache, legacy), ['a']);
  const confirmed = createBackfillState({
    chats: { a: { exhausted: true, reason: 'empty', attempts: 1 } },
  });
  assert.equal(confirmed.chats.a.exhausted, true);
  assert.deepEqual(pendingChats(cache, confirmed), []);
});

test('legacy completion lock is cleared when reason-less exhaustion is migrated', () => {
  const now = 1_700_000_000_000;
  const legacy = createBackfillState({
    completedAt: now,
    chats: { a: { exhausted: true, attempts: 1 } },
  });
  assert.equal(legacy.completedAt, null);
  assert.equal(legacy.chats.a.exhausted, false);

  const confirmed = createBackfillState({
    completedAt: now,
    chats: { a: { exhausted: true, reason: 'empty', attempts: 1 } },
  });
  assert.equal(confirmed.completedAt, now);
  assert.equal(confirmed.chats.a.exhausted, true);
});

test('stored completion lock is dropped when any restored chat still needs work', () => {
  const now = 1_700_000_000_000;
  const pending = createBackfillState({
    completedAt: now,
    chats: { a: { exhausted: false, reason: null, attempts: 2 } },
  });
  assert.equal(pending.completedAt, null);

  const failed = createBackfillState({
    completedAt: now,
    chats: { a: { exhausted: false, reason: 'timeout', failures: 1 } },
  });
  assert.equal(failed.completedAt, null);

  const confirmed = createBackfillState({
    completedAt: now,
    chats: { a: { exhausted: true, reason: 'empty', attempts: 2 } },
  });
  assert.equal(confirmed.completedAt, now);
});

test('pendingChats only returns chats with messages that are not exhausted', () => {
  const cache = {
    messages: new Map([
      ['m1', { id: 'm1', chat: { id: 'a' }, timestamp: 2 }],
      ['m2', { id: 'm2', chat: { id: 'b' }, timestamp: 1 }],
    ]),
  };
  const state = createBackfillState({ chats: { b: { exhausted: true, reason: 'empty' } } });
  assert.deepEqual(pendingChats(cache, state), ['a']);
});

test('markChunk, markExhausted, markFailed and markCompleted record distinct outcomes', () => {
  let state = createBackfillState();
  state = markChunk(state, 'a', 42, 1000);
  assert.deepEqual(state.chats.a, {
    attempts: 1, lastAdded: 42, exhausted: false, lastRequestedAt: 1000,
    failures: 0, reason: null,
  });
  state = markExhausted(state, 'a', 2000);
  assert.equal(state.chats.a.exhausted, true);
  assert.equal(state.chats.a.reason, 'empty');
  state = markFailed(state, 'b', 'timeout', 2500);
  assert.deepEqual(state.chats.b, {
    attempts: 0, lastAdded: 0, exhausted: false, lastRequestedAt: 2500,
    failures: 1, reason: 'timeout',
  });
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

test('backfill waits for history evidence instead of locking an empty cache', () => {
  assert.equal(hasBackfillEvidence({ messages: new Map() }, null), false);
  assert.equal(hasBackfillEvidence({ messages: new Map() }, { batches: 0 }), false);
  assert.equal(hasBackfillEvidence(
    { messages: new Map([['m1', { id: 'm1' }]]) },
    null,
  ), true);
  assert.equal(hasBackfillEvidence(
    { messages: new Map() },
    { batches: 3, messages: 100 },
  ), true);
});

test('runHistoryBackfill walks rounds and exhausts only confirmed empty replies', async () => {
  const cache = {
    chats: new Map([['a', { id: 'a' }], ['b', { id: 'b' }]]),
    messages: new Map([
      ['a1', { id: 'a1', chat: { id: 'a' }, timestamp: 10 }],
      ['b1', { id: 'b1', chat: { id: 'b' }, timestamp: 10 }],
    ]),
  };
  const calls = [];
  const replies = {
    a: [{ answered: true, added: 100 }, { answered: true, added: 100 }, { answered: true, added: 0 }],
    b: [{ answered: true, added: 100 }, { answered: true, added: 0 }],
  };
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
    waitForHistory: async (jid) => replies[jid].shift(),
    delay: async () => {},
    isActive: () => true,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(calls.length, 5);
  assert.deepEqual(calls.slice(0, 2).map(c => c.jid), ['a', 'b']);
  assert.equal(calls[0].count, 100);
  assert.equal(state.chats.b.exhausted, true);
  assert.equal(state.chats.b.reason, 'empty');
  assert.equal(result.messages, 300);
  assert.equal(result.completed, true);
  assert.equal(state.completedAt !== null, true);
  assert.equal(state.rounds, 3);
});

test('runHistoryBackfill keeps timed-out chats pending for a later retry', async () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' } }]]),
  };
  const state = createBackfillState();
  const result = await runHistoryBackfill({
    sock: { fetchMessageHistory: async () => {} },
    cache,
    state,
    buildRequest: () => ({ count: 100, key: { remoteJid: 'a', id: 'm1', fromMe: false }, timestamp: 1 }),
    waitForHistory: async () => ({ answered: false, added: 0 }),
    delay: async () => {},
    isActive: () => true,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(state.chats.a.exhausted, false);
  assert.equal(state.chats.a.failures, 1);
  assert.equal(state.chats.a.reason, 'timeout');
  assert.deepEqual(pendingChats(cache, state), ['a']);
  assert.equal(result.completed, false);
  assert.equal(state.completedAt, null);
});

test('runHistoryBackfill cancels waiter and keeps chat pending on request error', async () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' } }]]),
  };
  let cancelled = 0;
  const state = createBackfillState();
  await runHistoryBackfill({
    sock: { fetchMessageHistory: async () => { throw new Error('offline'); } },
    cache,
    state,
    buildRequest: () => ({ count: 100, key: { remoteJid: 'a', id: 'm1', fromMe: false }, timestamp: 1 }),
    waitForHistory: async () => ({ answered: false, added: 0 }),
    cancelWaiter: async () => { cancelled += 1; },
    delay: async () => {},
    isActive: () => true,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(cancelled, 1);
  assert.equal(state.chats.a.exhausted, false);
  assert.equal(state.chats.a.reason, 'error');
  assert.deepEqual(pendingChats(cache, state), ['a']);
});

test('runHistoryBackfill does not complete when there was no cache to process', async () => {
  const state = createBackfillState();
  const result = await runHistoryBackfill({
    sock: { fetchMessageHistory: async () => {} },
    cache: { messages: new Map() },
    state,
    buildRequest: () => { throw new Error('unused'); },
    waitForHistory: async () => ({ answered: false, added: 0 }),
    delay: async () => {},
    isActive: () => true,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(result.completed, false);
  assert.equal(state.completedAt, null);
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
    buildRequest: () => ({ count: 100, key: { remoteJid: 'a', id: 'm', fromMe: false }, timestamp: 1 }),
    waitForHistory: async () => ({ answered: true, added: 100 }),
    delay: async () => {},
    isActive: () => n < 1,
    onStateChange: () => {},
    diag: () => {},
  });
  assert.equal(n, 1);
  assert.equal(result.aborted, true);
});

test('runHistoryBackfill stops asking a chat after a second unanswered timeout', async () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' }, timestamp: 1 }]]),
  };
  let requests = 0;
  const state = createBackfillState({
    chats: { a: { attempts: 1, failures: 1, reason: 'timeout', exhausted: false } },
  });
  const result = await runHistoryBackfill({
    sock: { fetchMessageHistory: async () => { requests += 1; } },
    cache,
    state,
    buildRequest: () => ({ count: 100, key: { remoteJid: 'a', id: 'm1', fromMe: false }, timestamp: 1 }),
    waitForHistory: async () => ({ answered: false, added: 0 }),
    delay: async () => {},
    isActive: () => true,
    onStateChange: () => {},
    diag: () => {},
  });

  assert.equal(requests, 1);
  assert.equal(state.chats.a.exhausted, true);
  assert.equal(state.chats.a.reason, 'unanswered');
  assert.deepEqual(pendingChats(cache, state), []);
  assert.equal(result.completed, true);
});

test('restored unanswered chats stay excluded until the backfill lock expires', () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' }, timestamp: 1 }]]),
  };
  const completedAt = 1_700_000_000_000;
  const state = createBackfillState({
    completedAt,
    chats: { a: { attempts: 2, exhausted: true, reason: 'unanswered', failures: 2 } },
  });

  assert.equal(state.chats.a.exhausted, true);
  assert.equal(state.chats.a.reason, 'unanswered');
  assert.equal(state.completedAt, completedAt);
  assert.deepEqual(pendingChats(cache, state), []);
});

test('restored repeated timeouts are closed without another request', () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' }, timestamp: 1 }]]),
  };
  const state = createBackfillState({
    chats: { a: { attempts: 1, failures: 2, reason: 'timeout', exhausted: false } },
  });

  assert.equal(state.chats.a.exhausted, true);
  assert.equal(state.chats.a.reason, 'unanswered');
  assert.deepEqual(pendingChats(cache, state), []);
});

test('restored repeated failures without a reason are closed too', () => {
  const cache = {
    messages: new Map([['m1', { id: 'm1', chat: { id: 'a' }, timestamp: 1 }]]),
  };
  const state = createBackfillState({
    chats: { a: { attempts: 1, failures: 2, exhausted: false } },
  });

  assert.equal(state.chats.a.exhausted, true);
  assert.equal(state.chats.a.reason, 'unanswered');
  assert.deepEqual(pendingChats(cache, state), []);
});
