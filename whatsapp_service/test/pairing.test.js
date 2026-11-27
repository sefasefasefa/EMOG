const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  waitForSocketReady,
  requestPairingCodeWhenReady,
  describeDisconnect,
  pairRetryDelayMs,
  browserProfileForAttempt,
  persistentBrowserProfile,
  isIgnorableRuntimeError,
  extractDisconnectError,
  countryCodeForPhone,
  socketOptionsForPairing,
  PAIR_CODE_TTL_MS,
  PAIR_MAX_ATTEMPTS,
} = require('../src/pairing.js');

/** Minimal socket double: only the fields the pairing helpers touch. */
function fakeSocket({ open = true, hang = false } = {}) {
  let queryCalled = false;
  return {
    ws: { isOpen: open },
    authState: {
      creds: {
        pairingEphemeralKeyPair: { public: Buffer.alloc(32, 7) },
        noiseKey: { public: Buffer.alloc(32, 9) },
      },
    },
    ev: { emit: () => {} },
    generateMessageTag: () => 'IQID',
    get queryCalled() { return queryCalled; },
    query: async () => {
      queryCalled = true;
      if (hang) await new Promise((resolve) => setTimeout(resolve, 80));
      return { tag: 'iq', attrs: { id: 'IQID' }, content: [] };
    },
  };
}

test('waitForSocketReady resolves true when the websocket is open', async () => {
  assert.equal(await waitForSocketReady(fakeSocket({ open: true }), 100), true);
});

test('waitForSocketReady resolves false when the websocket stays closed', async () => {
  assert.equal(await waitForSocketReady(fakeSocket({ open: false }), 30), false);
});

test('requestPairingCodeWhenReady returns the generated code on a ready socket', async () => {
  const sock = fakeSocket();
  const code = await requestPairingCodeWhenReady(sock, '905321234567', { code: '12345678' });
  assert.equal(code, '12345678');
  assert.equal(sock.queryCalled, true);
});

test('requestPairingCodeWhenReady rejects with a timeout when code generation hangs', async () => {
  await assert.rejects(
    requestPairingCodeWhenReady(
      fakeSocket({ hang: true }),
      '905321234567',
      { readyTimeoutMs: 100, codeTimeoutMs: 20 },
    ),
    /Pairing zaman aşımı/,
  );
});

test('requestPairingCodeWhenReady rejects before sending the registration IQ when socket is not ready', async () => {
  const sock = fakeSocket({ open: false });
  await assert.rejects(
    requestPairingCodeWhenReady(sock, '905321234567', { readyTimeoutMs: 30 }),
    /soketi hazır olmadı/,
  );
  assert.equal(sock.queryCalled, false);
});

test('describeDisconnect maps Baileys codes to names and readable labels', () => {
  assert.equal(describeDisconnect({ output: { statusCode: 401 } }).name, 'loggedOut');
  assert.match(
    describeDisconnect({ output: { statusCode: 401 } }).label,
    /VPN\/proxy ve ağı kontrol et/,
  );
  assert.equal(describeDisconnect({ output: { statusCode: 428 } }).name, 'connectionClosed');
  assert.equal(describeDisconnect({ output: { statusCode: 515 } }).name, 'restartRequired');
  assert.equal(describeDisconnect({ output: { statusCode: 515 } }).label.includes('515'), true);
  assert.equal(describeDisconnect({}).name, 'unknown');
});

test('pairRetryDelayMs follows the bounded backoff schedule', () => {
  assert.equal(pairRetryDelayMs(1), 15000);
  assert.equal(pairRetryDelayMs(2), 60000);
  assert.equal(pairRetryDelayMs(3), 300000);
  assert.equal(pairRetryDelayMs(4), 900000);
  assert.equal(pairRetryDelayMs(5), null);
  assert.equal(PAIR_MAX_ATTEMPTS, 5);
  assert.equal(PAIR_CODE_TTL_MS, 120000);
});

test('pairing socket keeps full history sync so WhatsApp sends every chat', () => {
  const base = { syncFullHistory: true, shouldSyncHistoryMessage: () => true };
  const pairing = socketOptionsForPairing(base, true);
  assert.equal(pairing.syncFullHistory, true);
  assert.equal(typeof pairing.shouldSyncHistoryMessage, 'function');
  const normal = socketOptionsForPairing(base, false);
  assert.equal(normal.syncFullHistory, true);
  assert.equal(typeof normal.shouldSyncHistoryMessage, 'function');
});

test('countryCodeForPhone derives the correct locale for pairing', () => {
  assert.equal(countryCodeForPhone('905425549734'), 'TR');
  assert.equal(countryCodeForPhone('+90 532 123 45 67'), 'TR');
  assert.equal(countryCodeForPhone('15551234567'), 'US');
  assert.equal(countryCodeForPhone(''), '');
});

test('extractDisconnectError preserves raw WhatsApp failure context', () => {
  const detail = extractDisconnectError({
    message: 'Connection Failure',
    output: { statusCode: 401, payload: { message: 'Request Time-out' } },
    data: { node: { attrs: { code: '401', text: 'rate-overlimit' } } },
  });
  assert.equal(detail.message, 'Connection Failure');
  assert.equal(detail.statusCode, 401);
  assert.equal(detail.payloadMessage, 'Request Time-out');
  assert.match(detail.data, /rate-overlimit/);
});

test('isIgnorableRuntimeError filters Baileys passive IQ timeouts only', () => {
  assert.equal(isIgnorableRuntimeError({
    output: { statusCode: 408 }, message: 'Timed Out',
  }), true);
  assert.equal(isIgnorableRuntimeError(new Error('Timed Out')), true);
  assert.equal(isIgnorableRuntimeError({ output: { statusCode: 401 }, message: 'loggedOut' }), false);
  assert.equal(isIgnorableRuntimeError(new Error('boom')), false);
});

test('browser profile is the macOS Desktop preset for full history sync', () => {
  const first = browserProfileForAttempt(1);
  assert.deepEqual(first, ['Mac OS', 'Desktop', '14.4.1']);
  assert.deepEqual(browserProfileForAttempt(2), first);
  assert.deepEqual(browserProfileForAttempt(5), first);
  assert.deepEqual(persistentBrowserProfile(), first);
});
