const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  getWhatsAppVersion,
  VERSION_TTL_MS,
  resetVersionCache,
} = require('../src/wa-version.js');

test('getWhatsAppVersion fetches and returns a valid 3-part version', async () => {
  resetVersionCache();
  const version = await getWhatsAppVersion({
    now: 1000,
    fetcher: async () => ({ version: [2, 3000, 1033962578], isLatest: true }),
  });
  assert.deepEqual(version, [2, 3000, 1033962578]);
});

test('getWhatsAppVersion caches the result for the TTL', async () => {
  resetVersionCache();
  let calls = 0;
  const fetcher = async () => {
    calls += 1;
    return { version: [2, 3000, 1033962578], isLatest: true };
  };
  await getWhatsAppVersion({ now: 1000, fetcher });
  await getWhatsAppVersion({ now: 1000 + VERSION_TTL_MS - 1, fetcher });
  assert.equal(calls, 1);
  await getWhatsAppVersion({ now: 1000 + VERSION_TTL_MS + 1, fetcher });
  assert.equal(calls, 2);
});

test('getWhatsAppVersion fails soft when the fetcher throws or returns junk', async () => {
  resetVersionCache();
  assert.equal(await getWhatsAppVersion({
    fetcher: async () => { throw new Error('offline'); },
  }), null);
  resetVersionCache();
  assert.equal(await getWhatsAppVersion({
    fetcher: async () => ({ version: 'bad' }),
  }), null);
});
