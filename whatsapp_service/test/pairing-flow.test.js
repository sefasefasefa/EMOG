const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  createPairingState,
  shouldRetry,
  isTerminalFailure,
  isCurrentClient,
  shouldScheduleReconnect,
  canQueryServiceConfig,
  isPairSuccessUpdate,
  shouldReconnectAfterRestart,
  shouldFallBackToQr,
  hasPendingPairing,
  RESTART_RECONNECT_DELAY_MS,
  buildPairingOutcome,
  formatPairingOutcome,
  buildStatusPayload,
} = require('../src/pairing-flow.js');
const { PAIR_CODE_TTL_MS } = require('../src/pairing.js');

test('createPairingState tracks attempt, deadline and a fresh in-flight flag', () => {
  const state = createPairingState(2, 1000);
  assert.equal(state.attempt, 2);
  assert.equal(state.deadlineAt, 1000 + PAIR_CODE_TTL_MS);
  assert.equal(state.inFlight, false);
  assert.equal(state.phone, null);
});

test('isTerminalFailure is true only after the last allowed attempt', () => {
  assert.equal(isTerminalFailure(2, 3), false);
  assert.equal(isTerminalFailure(3, 3), true);
});

test('isCurrentClient rejects events from a replaced socket', () => {
  const sock = {};
  const entry = { sock, generation: 2 };
  assert.equal(isCurrentClient(entry, sock, 2), true);
  assert.equal(isCurrentClient(entry, sock, 1), false);
  assert.equal(isCurrentClient(entry, {}, 2), false);
  assert.equal(isCurrentClient(null, sock, 2), false);
});

test('shouldScheduleReconnect refuses stale clients, manual disconnect and pairing in progress', () => {
  const sock = {};
  const base = { sock, generation: 1, manualDisconnect: false, pairing: null };
  assert.equal(shouldScheduleReconnect(base, sock, 1, true), true);
  assert.equal(shouldScheduleReconnect(base, sock, 1, false), false);
  assert.equal(shouldScheduleReconnect(base, sock, 2, true), false);
  assert.equal(shouldScheduleReconnect({ ...base, manualDisconnect: true }, sock, 1, true), false);
  assert.equal(shouldScheduleReconnect({ ...base, pairing: { phone: '905321234567' } }, sock, 1, true), false);
});

test('shouldRetry stops at the configured maximum attempt', () => {
  assert.equal(shouldRetry(1, 3), true);
  assert.equal(shouldRetry(2, 3), true);
  assert.equal(shouldRetry(3, 3), false);
});

test('hasPendingPairing detects a 401 that happened during a code request', () => {
  assert.equal(hasPendingPairing({ pairing: { phone: '905425549734' } }, true), true);
  assert.equal(hasPendingPairing({ pairing: null }, true), true);
  assert.equal(hasPendingPairing({ pairing: null }, false), false);
});

test('a 401 rejection switches to QR instead of retrying the code path', () => {
  assert.equal(shouldFallBackToQr(401, 1), true);
  assert.equal(shouldFallBackToQr(401, 3), true);
  assert.equal(shouldFallBackToQr(408, 1), false);
  assert.equal(shouldFallBackToQr(515, 1), false);
});

test('pair-success and restartRequired are recognized, not treated as failures', () => {
  assert.equal(isPairSuccessUpdate({ isNewLogin: true, qr: undefined }), true);
  assert.equal(isPairSuccessUpdate({ isNewLogin: false }), false);
  assert.equal(isPairSuccessUpdate({ isNewLogin: true, qr: 'QR' }), false);
  assert.equal(shouldReconnectAfterRestart(515), true);
  assert.equal(shouldReconnectAfterRestart(401), false);
  assert.equal(RESTART_RECONNECT_DELAY_MS, 1500);
});

test('pairing outcome records elapsed time and cleanup context in one line', () => {
  const outcome = buildPairingOutcome({
    sinceRequestMs: 5100,
    sinceCodeMs: 4250,
    sessionCleaned: true,
    generation: 1,
    codeGenerated: true,
    reasonCode: 401,
    reasonName: 'loggedOut',
    errorMessage: 'Connection Failure',
    source: 'socket_close',
    reconnectScheduled: false,
  });
  assert.equal(outcome.step, 'pairing_outcome');
  assert.equal(outcome.detail.sinceCodeMs, 4250);
  assert.equal(outcome.detail.sessionCleaned, true);
  assert.equal(outcome.detail.reasonCode, 401);
  const line = formatPairingOutcome('user-1', outcome);
  assert.match(line, /PAIRING_OUTCOME sinceCode=4250ms/);
  assert.match(line, /sessionCleaned=true/);
  assert.match(line, /reason=401\/loggedOut/);
  assert.match(line, /source=socket_close/);
  assert.match(line, /reconnect=false/);
});

test('service config is only queried when a service token is configured', () => {
  assert.equal(canQueryServiceConfig(''), false);
  assert.equal(canQueryServiceConfig(null), false);
  assert.equal(canQueryServiceConfig('secret-token'), true);
});

test('buildStatusPayload exposes pairing error and retry fields to the UI', () => {
  const payload = buildStatusPayload({
    pairingError: '428',
    retryAttempt: 2,
    deadlineAt: 5000,
  }, 1000);
  assert.equal(payload.pairingError, '428');
  assert.equal(payload.retryAttempt, 2);
  assert.equal(payload.deadlineAt, 5000);
});

test('buildStatusPayload returns null fields when no pairing is in progress', () => {
  const payload = buildStatusPayload({}, 1000);
  assert.equal(payload.pairingError, null);
  assert.equal(payload.retryAttempt, null);
  assert.equal(payload.nextRetryAt, null);
  assert.equal(payload.deadlineAt, null);
});
