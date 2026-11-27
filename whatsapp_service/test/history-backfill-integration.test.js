const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  createHistoryWaiterRegistry,
  resolveHistoryWaiters,
  resolveWaitersFromPayload,
} = require('../src/history-waiters.js');
const { createBackfillState, pendingChats } = require('../src/history-backfill.js');

test('resolveHistoryWaiters only resolves the matching chat waiter', async () => {
  const registry = createHistoryWaiterRegistry();
  const a = registry.wait('a@g.us', 1000);
  const b = registry.wait('b@g.us', 1000);

  assert.equal(resolveHistoryWaiters(registry, 'b@g.us', 7), true);
  assert.equal(await b, 7);

  resolveHistoryWaiters(registry, 'a@g.us', 3);
  assert.equal(await a, 3);
  assert.equal(registry.waiters.size, 0);
});

test('resolveWaitersFromPayload counts newly added messages per chat', async () => {
  const registry = createHistoryWaiterRegistry();
  const a = registry.wait('a@g.us', 1000);
  const b = registry.wait('b@g.us', 1000);

  const resolved = resolveWaitersFromPayload(registry, [
    { id: '1', chat: { id: 'a@g.us' } },
    { id: '2', chat: { id: 'a@g.us' } },
    { id: '3', chat: { id: 'c@g.us' } },
  ]);

  assert.deepEqual(resolved, { 'a@g.us': 2 });
  assert.equal(await a, 2);
  assert.equal(await b, 0);
  assert.equal(registry.waiters.size, 0);
});

test('backfill integration skips chats restored as exhausted', () => {
  const cache = {
    messages: new Map([
      ['m1', { id: 'm1', chat: { id: 'a@g.us' } }],
      ['m2', { id: 'm2', chat: { id: 'b@g.us' } }],
    ]),
  };
  const saved = { chats: { 'a@g.us': { attempts: 2, exhausted: true } }, rounds: 2 };
  const state = createBackfillState(saved);
  assert.deepEqual(pendingChats(cache, state), ['b@g.us']);
  assert.equal(state.rounds, 2);
});
