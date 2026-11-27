const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs-extra');
const os = require('node:os');
const path = require('node:path');

const {
  sessionDir,
  clearSession,
  restrictSessionPermissions,
  createAuthState,
  encryptJson,
  decryptJson,
  isValidUserId,
} = require('../src/session-store.js');

const KEY = 'a'.repeat(64);

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'emog-session-'));
}

test('sessionDir isolates a valid user id under its own directory', () => {
  assert.equal(path.basename(sessionDir('42')), 'user_42');
  assert.equal(path.basename(path.dirname(sessionDir('42'))), path.basename(path.dirname(sessionDir('7'))));
});

test('sessionDir rejects ids that could escape the session root', () => {
  for (const bad of ['../etc', 'a/b', '', '..', 'a b']) {
    assert.throws(() => sessionDir(bad), /userId/, `expected rejection for ${bad}`);
    assert.equal(isValidUserId(bad), false);
  }
  assert.equal(isValidUserId('905321234567'), true);
});

test('createAuthState refuses to overwrite encrypted creds without a usable key', async () => {
  const dir = tempDir();
  try {
    const first = await createAuthState(dir, KEY);
    first.state.creds.noise = 'secret-noise-12345';
    await first.saveCreds();
    await assert.rejects(createAuthState(dir), /anahtar|KEY|Şifreli/i);
    await assert.rejects(createAuthState(dir, 'b'.repeat(64)), /anahtar|KEY|Şifreli/i);
    const raw = await fs.readFile(path.join(dir, 'creds.json'), 'utf8');
    assert.equal(raw.includes('secret-noise-12345'), false);
  } finally {
    await fs.remove(dir);
  }
});

test('encryptJson/decryptJson roundtrip hides plaintext and restores it', () => {
  const plain = JSON.stringify({ creds: 'super-secret-noise-12345' });
  const encrypted = encryptJson(plain, KEY);
  assert.equal(encrypted.includes('super-secret-noise-12345'), false);
  assert.equal(decryptJson(encrypted, KEY), plain);
});

test('decryptJson rejects tampered ciphertext', () => {
  const encrypted = encryptJson('{"v":1}', KEY);
  const payload = JSON.parse(encrypted);
  payload.data = payload.data.slice(0, -4) + 'AAAA';
  assert.throws(() => decryptJson(JSON.stringify(payload), KEY));
});

test('decryptJson still reads legacy plaintext JSON', () => {
  const plain = '{"creds":{"noise":"abc"}}';
  assert.equal(decryptJson(plain, KEY), plain);
});

test('restrictSessionPermissions is best-effort and keeps the directory usable', async () => {
  const dir = tempDir();
  try {
    await restrictSessionPermissions(dir);
    assert.equal(fs.existsSync(dir), true);
  } finally {
    await fs.remove(dir);
  }
});

test('createAuthState persists encrypted creds and reloads them with the same key', async () => {
  const dir = tempDir();
  try {
    const first = await createAuthState(dir, KEY);
    first.state.creds.noise = 'secret-noise-12345';
    await first.saveCreds();
    const raw = await fs.readFile(path.join(dir, 'creds.json'), 'utf8');
    assert.equal(raw.includes('secret-noise-12345'), false);
    const second = await createAuthState(dir, KEY);
    assert.equal(second.state.creds.noise, 'secret-noise-12345');
  } finally {
    await fs.remove(dir);
  }
});

test('createAuthState reads legacy plaintext creds when a key is configured', async () => {
  const dir = tempDir();
  try {
    const plain = JSON.stringify({ noise: 'legacy-noise' });
    await fs.writeFile(path.join(dir, 'creds.json'), plain, 'utf8');
    const state = await createAuthState(dir, KEY);
    assert.equal(state.state.creds.noise, 'legacy-noise');
  } finally {
    await fs.remove(dir);
  }
});

test('clearSession removes only the requested user session', async () => {
  const root = process.env.SESSION_DIR || path.join(__dirname, '..', 'sessions');
  const dir = path.join(root, 'user_99999999');
  await fs.ensureDir(dir);
  await fs.writeFile(path.join(dir, 'creds.json'), '{}', 'utf8');
  await clearSession('99999999');
  assert.equal(fs.existsSync(dir), false);
});
