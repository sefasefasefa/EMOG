const { test } = require('node:test');
const assert = require('node:assert/strict');

const {
  recordDiagnostic,
  getDiagnostics,
  clearDiagnostics,
  maskPhone,
} = require('../src/diagnostics.js');

test('maskPhone keeps only country prefix and last two digits', () => {
  assert.equal(maskPhone('+90 532 123 45 67'), '905***67');
  assert.equal(maskPhone(''), '***');
});

test('diagnostics buffer keeps events in order and respects the limit', () => {
  clearDiagnostics('diag-user-a');
  for (let i = 0; i < 5; i += 1) {
    recordDiagnostic('diag-user-a', `step-${i}`, 'info', { i });
  }
  const events = getDiagnostics('diag-user-a', 3);
  assert.equal(events.length, 3);
  assert.deepEqual(events.map((e) => e.step), ['step-2', 'step-3', 'step-4']);
  assert.match(events[0].at, /^\d{4}-\d{2}-\d{2}T/);
});

test('diagnostics redact pairing codes, creds and tokens', () => {
  clearDiagnostics('diag-user-b');
  recordDiagnostic('diag-user-b', 'code_error', 'error', {
    phone: '+905321234567',
    code: '12345678',
    creds: { noise: 'secret' },
    token: 'secret-token',
    message: 'Connection Closed',
  });
  const event = getDiagnostics('diag-user-b', 1)[0];
  const text = JSON.stringify(event);
  assert.equal(text.includes('12345678'), false);
  assert.equal(text.includes('secret-token'), false);
  assert.equal(text.includes('905321234567'), false);
  assert.match(event.detail.phone, /\*\*\*/);
  assert.equal(event.detail.message, 'Connection Closed');
});

test('numeric disconnect codes and boolean flags are not redacted', () => {
  clearDiagnostics('diag-user-e');
  recordDiagnostic('diag-user-e', 'connection_close', 'error', {
    code: 401,
    hasQr: false,
    name: 'loggedOut',
  });
  const detail = getDiagnostics('diag-user-e', 1)[0].detail;
  assert.equal(detail.code, 401);
  assert.equal(detail.hasQr, false);
  assert.equal(detail.name, 'loggedOut');
});

test('diagnostics are isolated per user', () => {
  clearDiagnostics('diag-user-c');
  clearDiagnostics('diag-user-d');
  recordDiagnostic('diag-user-c', 'only-c');
  assert.equal(getDiagnostics('diag-user-d').length, 0);
  assert.equal(getDiagnostics('diag-user-c').length, 1);
});
