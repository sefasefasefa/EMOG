const { test } = require('node:test');
const assert = require('node:assert/strict');

const { requestVerifiedPairingCode } = require('../src/pairing.js');

/**
 * Baileys 6.7.24 gönderir: IQ'yu fire-and-forget yazar, kodu yerelde üretir
 * ve `creds.me`'i sunucu onayından önce yazar. Test soketi bunu yakalar:
 * yalnızca `query` kullanılabilir, `sendNode`/eski requestPairingCode hata verir.
 */
function fakeSocket({ serverError = null } = {}) {
  const queries = [];
  const events = [];
  const creds = {
    pairingEphemeralKeyPair: { public: Buffer.alloc(32, 7) },
    noiseKey: { public: Buffer.alloc(32, 9) },
  };
  let meSeenByServer = undefined;
  const sock = {
    ws: { isOpen: true },
    authState: { creds, keys: {} },
    ev: { emit: (name, payload) => events.push({ name, payload }) },
    generateMessageTag: () => 'IQID',
    sendNode: () => { throw new Error('sendNode sunucu sonucunu beklemeden yazar'); },
    requestPairingCode: async () => { throw new Error('bozuk Baileys uygulaması kullanıldı'); },
    query: async (node) => {
      queries.push(node);
      meSeenByServer = creds.me;
      if (serverError) throw serverError;
      return { tag: 'iq', attrs: { type: 'result', id: 'IQID' }, content: [] };
    },
  };
  return { sock, creds, queries, events, meSeenByServer: () => meSeenByServer };
}

function companionRegNode(node) {
  const reg = node.content.find((child) => child.tag === 'link_code_companion_reg');
  assert.ok(reg, 'link_code_companion_reg düğümü gönderilmedi');
  return reg;
}

function companionField(node, tag) {
  return companionRegNode(node).content.find((child) => child.tag === tag)?.content;
}

test('kayıt IQ companion_platform_display alanında WhatsApp tarafından kabul edilen değeri gönderir', async () => {
  const { sock, queries } = fakeSocket();

  const code = await requestVerifiedPairingCode(sock, '905425549734');

  assert.match(code, /^[A-Z0-9]{8}$/);
  assert.equal(queries.length, 1);
  assert.equal(companionField(queries[0], 'companion_platform_display'), 'Chrome (Windows)');
  assert.equal(companionField(queries[0], 'companion_platform_id'), '7');
  assert.equal(companionRegNode(queries[0]).attrs.jid, '905425549734@s.whatsapp.net');
  assert.equal(companionRegNode(queries[0]).attrs.stage, 'companion_hello');
  assert.equal(queries[0].attrs.xmlns, 'md');
});

test('companion_hello sunucu tarafından kabul edilmeden creds.me yazılmaz', async () => {
  const { sock, creds, meSeenByServer } = fakeSocket();

  await requestVerifiedPairingCode(sock, '905425549734');

  assert.equal(meSeenByServer(), undefined);
  assert.deepEqual(creds.me, { id: '905425549734@s.whatsapp.net', name: '~' });
});

test('sunucu kaydı reddettiğinde kod döndürülmez ve oturum kirlenmez', async () => {
  const { sock, creds, events } = fakeSocket({ serverError: new Error('400 bad-request') });

  await assert.rejects(
    requestVerifiedPairingCode(sock, '905425549734'),
    /400 bad-request/,
  );

  assert.equal(creds.me, undefined);
  assert.equal(creds.pairingCode, undefined);
  assert.equal(events.some((event) => event.name === 'creds.update'), false);
});
