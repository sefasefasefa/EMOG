const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('events');

const { installPairingNotificationGuard } = require('../src/pairing.js');

function notification(type, children = []) {
  return {
    tag: 'notification',
    attrs: { type, id: 'n1' },
    content: children.length ? [{ tag: 'link_code_companion_reg', attrs: {}, content: children }] : [],
  };
}

const pairingData = [
  { tag: 'primary_identity_pub', attrs: {}, content: Buffer.from('identity') },
  { tag: 'link_code_pairing_wrapped_primary_ephemeral_pub', attrs: {}, content: Buffer.from('wrapped') },
  { tag: 'link_code_pairing_ref', attrs: {}, content: Buffer.from('ref') },
];

function harness() {
  const ws = new EventEmitter();
  const acked = [];
  const sock = {
    ws,
    sendMessageAck: (node) => { acked.push(node.attrs.id); return Promise.resolve(); },
  };
  const delivered = [];
  const skipped = [];
  const seen = [];
  const restore = installPairingNotificationGuard(sock, {
    onNotification: (node) => seen.push(node.attrs.id),
    onIncomplete: (node) => skipped.push(node.attrs.type),
  });
  ws.on('CB:notification', (node) => delivered.push(node.attrs.type));
  return { ws, sock, delivered, skipped, seen, acked, restore };
}

test('kayıt verisi taşımayan link_code_companion_reg bildirimi Baileys işleyicisine ulaşmaz ve ACK lenir', () => {
  const { ws, delivered, skipped, seen, acked, restore } = harness();
  const node = notification('link_code_companion_reg');

  // Baileys aynı node'u birden fazla CB:notification deseniyle yayar.
  ws.emit('CB:notification,type:link_code_companion_reg', node);
  ws.emit('CB:notification', node);

  assert.deepEqual(delivered, []);
  assert.deepEqual(skipped, ['link_code_companion_reg']);
  assert.deepEqual(seen, ['n1']);
  assert.deepEqual(acked, ['n1']);
  restore();
});

test('tam kayıt verisi olan bildirim Baileys işleyicisine iletilir, tanılama tek kaydedilir', () => {
  const { ws, delivered, skipped, seen, acked, restore } = harness();
  const node = notification('link_code_companion_reg', pairingData);

  ws.emit('CB:notification,type:link_code_companion_reg', node);
  ws.emit('CB:notification', node);

  // Sadece genel CB:notification dinleyicisi teslim alır; tanılama yine tek kaydedilir.
  assert.deepEqual(delivered, ['link_code_companion_reg']);
  assert.deepEqual(skipped, []);
  assert.deepEqual(seen, ['n1']);
  assert.deepEqual(acked, []);
  restore();
});

test('diğer bildirimler ve companion_reg_refresh değiştirilmeden iletilir', () => {
  const { ws, delivered, skipped, restore } = harness();

  ws.emit('CB:notification', { tag: 'notification', attrs: { type: 'companion_reg_refresh', id: 'n2' }, content: [] });
  ws.emit('CB:notification', { tag: 'notification', attrs: { type: 'account_sync', id: 'n3' }, content: [] });

  assert.deepEqual(delivered, ['companion_reg_refresh', 'account_sync']);
  assert.deepEqual(skipped, []);
  restore();
});

test('aynı sokete ikinci koruma kurulmaz ve restore sonrası normal emit geri gelir', () => {
  const { ws, delivered, restore } = harness();
  installPairingNotificationGuard({ ws });
  const node = notification('link_code_companion_reg');

  ws.emit('CB:notification', node);
  assert.deepEqual(delivered, []);

  restore();
  ws.emit('CB:notification', node);
  assert.deepEqual(delivered, ['link_code_companion_reg']);
});
