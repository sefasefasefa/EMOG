const { test } = require('node:test');
const assert = require('node:assert/strict');
const { proto } = require('@whiskeysockets/baileys');

const {
  applyWhatsAppPlatformPatch,
  restoreWhatsAppPlatform,
  pairingPlatformPlan,
} = require('../src/wa-platform.js');

test('pairing uses MACOS only for the handshake and restores WEB afterwards', () => {
  assert.deepEqual(pairingPlatformPlan(true), {
    patchBeforeSocket: false,
    restoreAfterOpen: false,
  });
  assert.deepEqual(pairingPlatformPlan(false), {
    patchBeforeSocket: false,
    restoreAfterOpen: false,
  });
});

test('platform patch is disabled by default so full history sync stays intact', () => {
  restoreWhatsAppPlatform();
  const original = proto.ClientPayload.UserAgent.Platform.WEB;
  const result = applyWhatsAppPlatformPatch(false);
  assert.equal(result.applied, false);
  assert.equal(proto.ClientPayload.UserAgent.Platform.WEB, original);
});

test('platform patch can be opted into explicitly', () => {
  restoreWhatsAppPlatform();
  const original = proto.ClientPayload.UserAgent.Platform.WEB;
  const result = applyWhatsAppPlatformPatch(true);
  assert.equal(result.applied, true);
  assert.equal(proto.ClientPayload.UserAgent.Platform.WEB, 24);
  assert.equal(result.from, original);
  restoreWhatsAppPlatform();
  assert.equal(proto.ClientPayload.UserAgent.Platform.WEB, original);
});
