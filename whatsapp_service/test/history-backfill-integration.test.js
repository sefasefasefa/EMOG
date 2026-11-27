const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  createHistoryWaiterRegistry,
  resolveHistoryWaiters,
  resolveWaitersFromPayload,
  resolveWaitersFromHistoryPayload,
} = require('../src/history-waiters.js');
const { createBackfillState, pendingChats } = require('../src/history-backfill.js');

test('waiter replies distinguish an answered chunk from a timeout', async () => {
  const registry = createHistoryWaiterRegistry();
  const pending = registry.wait('a@g.us', 5000);
  const timedOut = registry.wait('b@g.us', 5);

  assert.equal(resolveHistoryWaiters(registry, 'a@g.us', 7), true);
  assert.deepEqual(await pending, { answered: true, added: 7 });
  assert.deepEqual(await timedOut, { answered: false, added: 0 });
  assert.equal(registry.waiters.size, 0);
});

test('resolveWaitersFromPayload only resolves chats with newly added messages', async () => {
  const registry = createHistoryWaiterRegistry();
  const a = registry.wait('a@g.us', 1000);
  const b = registry.wait('b@g.us', 1000);

  const resolved = resolveWaitersFromPayload(registry, [
    { id: '1', chat: { id: 'a@g.us' } },
    { id: '2', chat: { id: 'a@g.us' } },
    { id: '3', chat: { id: 'c@g.us' } },
  ]);

  assert.deepEqual(resolved, { 'a@g.us': 2 });
  assert.deepEqual(await a, { answered: true, added: 2 });
  assert.equal(registry.waiters.get('b@g.us')?.timer !== undefined, true);
  registry.cancelAll();
  assert.deepEqual(await b, { answered: false, added: 0 });
});

test('empty on-demand history payload confirms the pending chat is exhausted', async () => {
  const registry = createHistoryWaiterRegistry();
  const pending = registry.wait('a@g.us', 1000);

  const resolved = resolveWaitersFromHistoryPayload(
    registry,
    { syncType: 3, messages: [] },
    [],
  );

  assert.deepEqual(resolved, { 'a@g.us': 0 });
  assert.deepEqual(await pending, { answered: true, added: 0 });
});

test('history payload from another chat does not answer the pending waiter', async () => {
  const registry = createHistoryWaiterRegistry();
  const pending = registry.wait('a@g.us', 1000);
  const unrelated = { id: 'x', key: { remoteJid: 'other@g.us' } };

  const resolved = resolveWaitersFromHistoryPayload(
    registry,
    { syncType: 3, messages: [unrelated] },
    [{ id: 'x', chat: { id: 'other@g.us' } }],
  );

  assert.deepEqual(resolved, {});
  assert.equal(registry.waiters.has('a@g.us'), true);
  registry.cancelAll();
  assert.deepEqual(await pending, { answered: false, added: 0 });
});

test('duplicate on-demand messages for the requested chat confirm exhaustion', async () => {
  const registry = createHistoryWaiterRegistry();
  const pending = registry.wait('a@g.us', 1000);
  const duplicate = { id: 'known', key: { remoteJid: 'a@g.us' } };

  const resolved = resolveWaitersFromHistoryPayload(
    registry,
    { syncType: 3, messages: [duplicate] },
    [],
  );

  assert.deepEqual(resolved, { 'a@g.us': 0 });
  assert.deepEqual(await pending, { answered: true, added: 0 });
});

test('backfill integration skips chats restored as exhausted', () => {
  const cache = {
    messages: new Map([
      ['m1', { id: 'm1', chat: { id: 'a@g.us' } }],
      ['m2', { id: 'm2', chat: { id: 'b@g.us' } }],
    ]),
  };
  const saved = {
    chats: { 'a@g.us': { attempts: 2, exhausted: true, reason: 'empty' } },
    rounds: 2,
  };
  const state = createBackfillState(saved);
  assert.deepEqual(pendingChats(cache, state), ['b@g.us']);
  assert.equal(state.rounds, 2);
});
