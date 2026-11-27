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
