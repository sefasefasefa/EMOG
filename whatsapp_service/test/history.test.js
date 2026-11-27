const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  buildHistoryRequest,
  createHistoryStats,
  updateHistoryStats,
  DEFAULT_HISTORY_COUNT,
} = require('../src/history.js');

test('buildHistoryRequest validates chat JID and oldest message cursor', () => {
  const req = buildHistoryRequest({
    chatJid: '905321234567@s.whatsapp.net',
    count: 25,
    oldestMsgId: 'ABC123',
    oldestMsgTimestamp: 1700000000000,
    oldestMsgFromMe: true,
  });
  assert.equal(req.count, 25);
  assert.deepEqual(req.key, {
    remoteJid: '905321234567@s.whatsapp.net',
    id: 'ABC123',
    fromMe: true,
  });
  assert.equal(req.timestamp, 1700000000000);
});

test('buildHistoryRequest clamps count and rejects bad cursors', () => {
  assert.throws(() => buildHistoryRequest({ chatJid: 'bad', oldestMsgId: 'x', oldestMsgTimestamp: 1 }));
  assert.throws(() => buildHistoryRequest({ chatJid: 'a@b.net', oldestMsgTimestamp: 1 }));
  assert.throws(() => buildHistoryRequest({ chatJid: 'a@b.net', oldestMsgId: 'x' }));
  const req = buildHistoryRequest({
    chatJid: 'a@b.net', oldestMsgId: 'x', oldestMsgTimestamp: 1, count: 99999,
  });
  assert.equal(req.count, 500);
  assert.equal(DEFAULT_HISTORY_COUNT, 50);
});

test('history stats accumulate batches and detect the final isLatest batch', () => {
  let stats = createHistoryStats();
  stats = updateHistoryStats(stats, {
    chats: [{ id: 'a' }, { id: 'b' }],
    contacts: [{ id: 'c' }],
    messages: [{ key: { id: '1' } }, { key: { id: '2' } }],
    isLatest: false,
  }, 1000);
  assert.equal(stats.batches, 1);
  assert.equal(stats.chats, 2);
  assert.equal(stats.messages, 2);
  assert.equal(stats.contacts, 1);
  assert.equal(stats.latest, false);
  stats = updateHistoryStats(stats, { messages: [{ key: { id: '3' } }], isLatest: true }, 2000);
  assert.equal(stats.batches, 2);
  assert.equal(stats.messages, 3);
  assert.equal(stats.latest, true);
  assert.equal(stats.lastSyncAt, 2000);
});
