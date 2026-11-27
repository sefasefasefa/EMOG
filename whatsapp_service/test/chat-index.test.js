'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  isIgnoredJid,
  syncChatsFromMessages,
  oldestMessageForChat,
} = require('../src/chat-index');

test('sohbet listesi mesajlardan türetilir ve en yeni mesaj önizleme olur', () => {
  const chats = new Map();
  const messages = [
    { chat: { id: '120363@g.us', name: ' Grup ', isGroup: true }, body: 'eski', timestamp: 1000 },
    { chat: { id: '120363@g.us', name: ' Grup ', isGroup: true }, body: 'yeni', timestamp: 2000, fromMe: true },
    { chat: { id: '9055@s.whatsapp.net', name: 'Esen' }, body: 'merhaba', timestamp: 1500 },
  ];

  assert.equal(syncChatsFromMessages(chats, messages), 2);
  assert.deepEqual(chats.get('120363@g.us').lastMessage, {
    body: 'yeni', fromMe: true, timestamp: 2000,
  });
  assert.equal(chats.get('9055@s.whatsapp.net').name, 'Esen');
  assert.equal(syncChatsFromMessages(chats, messages), 0);
});

test('broadcast JID’leri sohbet olarak eklenmez', () => {
  const chats = new Map();
  syncChatsFromMessages(chats, [
    { chat: { id: 'status@broadcast' }, body: 'status', timestamp: 1 },
    { chat: { id: '123@broadcast' }, body: 'status', timestamp: 1 },
    { chat: { id: '9055@s.whatsapp.net' }, body: 'ok', timestamp: 1 },
  ]);
  assert.deepEqual(Array.from(chats.keys()), ['9055@s.whatsapp.net']);
  assert.ok(isIgnoredJid('status@broadcast'));
});

test('sohbetin en eski mesajı on-demand istek için bulunur', () => {
  const messages = [
    { chat: { id: 'a@g.us' }, id: 'yeni', timestamp: 3000 },
    { chat: { id: 'a@g.us' }, id: 'eski', timestamp: 1000 },
    { chat: { id: 'b@g.us' }, id: 'diger', timestamp: 2000 },
  ];
  assert.equal(oldestMessageForChat(messages, 'a@g.us').id, 'eski');
  assert.equal(oldestMessageForChat(messages, 'b@g.us').id, 'diger');
  assert.equal(oldestMessageForChat(messages, 'yok@g.us'), null);
});
