'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const {
  createContactBook,
  attachContactSync,
  resolveDisplayName,
  collectContacts,
  ensureChatSubject,
  isUsableSubject,
  resolveSenderName,
  readableChatLabel,
  resolveChatDisplay,
  isSubjectJid,
  resetChatSubjectFailures,
  missingSubjectChats,
  fillMissingChatSubjects,
  displayChat,
} = require('../src/contact-book');

function makeCache() {
  return { contacts: new Map(), contactBook: createContactBook() };
}

function fakeSocket() {
  const handlers = {};
  return {
    handlers,
    ev: {
      on(event, handler) {
        handlers[event] = handler;
      },
    },
  };
}

test('Baileys contacts.upsert saved name wins over pushname', () => {
  const cache = makeCache();
  const sock = fakeSocket();
  attachContactSync(sock, '1', cache);

  sock.handlers['contacts.upsert']([
    { id: '120363346672474295@lid', jid: '905551234567@s.whatsapp.net', name: 'Kayıtlı İsim', notify: 'Pushname' },
  ]);

  assert.equal(
    cache.contactBook.resolveDisplay('120363346672474295@lid', 'Pushname'),
    'Kayıtlı İsim',
  );
  // Aynı kişi telefon numarasıyla (JID) göründüğünde de çözülmeli.
  assert.equal(
    cache.contactBook.resolveDisplay('905551234567@s.whatsapp.net', 'Pushname'),
    'Kayıtlı İsim',
  );
});

test('contacts.update keeps aliases and updates the saved name', () => {
  const cache = makeCache();
  const book = cache.contactBook;
  book.upsertAll([
    { id: '111@lid', jid: '905550000001@s.whatsapp.net', name: 'Eski Ad', notify: 'Nick' },
  ]);
  book.updateAll([{ id: '111@lid', name: 'Yeni Ad' }]);

  assert.equal(book.resolveDisplay('905550000001@s.whatsapp.net', 'Nick'), 'Yeni Ad');
  assert.equal(book.list().length, 1);
});

test('messaging-history.set populates saved contacts and group subjects', () => {
  const cache = makeCache();
  const sock = fakeSocket();
  attachContactSync(sock, '1', cache);

  sock.handlers['messaging-history.set']({
    contacts: [{ id: '222@s.whatsapp.net', name: 'Geçmiş Kişi' }],
    chats: [{ id: '333-444@g.us', name: 'Aile Grubu' }],
  });

  assert.equal(cache.contactBook.resolveDisplay('222@s.whatsapp.net', '222'), 'Geçmiş Kişi');
  assert.equal(cache.contactBook.getChatName('333-444@g.us'), 'Aile Grubu');
});

test('group subject arrives via groups.update', () => {
  const cache = makeCache();
  const book = cache.contactBook;
  book.upsertChats([{ id: '999@g.us', subject: 'Önce' }]);
  book.updateChats([{ id: '999@g.us', subject: 'Sonra' }]);

  assert.equal(book.getChatName('999@g.us'), 'Sonra');
});

test('message-learned pushname never overwrites a saved name', () => {
  const cache = makeCache();
  const book = cache.contactBook;
  book.upsertAll([{ id: '444@s.whatsapp.net', name: 'Defter Adı' }]);
  book.learnFromMessage('444@s.whatsapp.net', 'Pushname');

  assert.equal(book.resolveDisplay('444@s.whatsapp.net', 'Pushname'), 'Defter Adı');
  assert.equal(book.get('444@s.whatsapp.net').pushname, 'Pushname');
});

test('resolveDisplayName /api chats helper prefers saved contact name', () => {
  const cache = makeCache();
  cache.contactBook.upsertAll([{ id: '555@s.whatsapp.net', name: 'Gerçek Ad' }]);

  assert.equal(resolveDisplayName(cache, '555@s.whatsapp.net', 'Pushname'), 'Gerçek Ad');
  assert.equal(resolveDisplayName(cache, '555@s.whatsapp.net', '555'), 'Gerçek Ad');
  assert.equal(resolveDisplayName(cache, '666@s.whatsapp.net', '666'), '666');
});

test('collectContacts exposes saved name, pushname and number', () => {
  const cache = makeCache();
  cache.contactBook.upsertAll([
    { id: '777@lid', jid: '905550000007@s.whatsapp.net', name: 'Defter', notify: 'Takma' },
  ]);

  const contacts = collectContacts(cache);
  assert.equal(contacts.length, 1);
  assert.equal(contacts[0].name, 'Defter');
  assert.equal(contacts[0].pushname, 'Takma');
  assert.equal(contacts[0].number, '905550000007');
});

test('ensureChatSubject resolves a group subject via groupMetadata', async () => {
  const cache = makeCache();
  let calls = 0;
  const sock = {
    groupMetadata: async (jid) => {
      calls += 1;
      return { id: jid, subject: 'Aile Grubu' };
    },
  };

  assert.equal(await ensureChatSubject(cache, sock, '120363431605328449@g.us'), 'Aile Grubu');
  assert.equal(cache.contactBook.getChatName('120363431605328449@g.us'), 'Aile Grubu');
  // Ikinci cagirida ag istegi tekrarlanmamali.
  assert.equal(await ensureChatSubject(cache, sock, '120363431605328449@g.us'), 'Aile Grubu');
  assert.equal(calls, 1);
});

test('ensureChatSubject resolves newsletter name via newsletterMetadata(jid, ...)', async () => {
  const cache = makeCache();
  let seenType = '';
  const sock = {
    newsletterMetadata: async (type, key) => {
      seenType = type;
      return { id: key, name: 'Haber Kanali' };
    },
  };

  assert.equal(await ensureChatSubject(cache, sock, '120363431605328449@newsletter'), 'Haber Kanali');
  assert.equal(seenType, 'jid');
});

test('ensureChatSubject unwraps { text } newsletter names and heals bad cache', async () => {
  const cache = makeCache();
  cache.contactBook.upsertChats([{ id: 'chan@newsletter', name: '[object Object]' }]);
  let calls = 0;
  const sock = {
    newsletterMetadata: async (type, key) => {
      calls += 1;
      return { id: key, thread_metadata: { name: { text: 'Haber Kanali' } } };
    },
  };

  assert.equal(await ensureChatSubject(cache, sock, 'chan@newsletter'), 'Haber Kanali');
  assert.equal(cache.contactBook.getChatName('chan@newsletter'), 'Haber Kanali');
  assert.equal(calls, 1);
  assert.equal(resolveChatDisplay(cache, 'chan@newsletter', '123'), 'Haber Kanali');
});

test('ensureChatSubject negative-caches failures and retries after reset', async () => {
  const cache = makeCache();
  let calls = 0;
  const sock = {
    groupMetadata: async () => {
      calls += 1;
      throw new Error('offline');
    },
  };

  assert.equal(await ensureChatSubject(cache, sock, '111@g.us'), '');
  assert.equal(await ensureChatSubject(cache, sock, '111@g.us'), '');
  assert.equal(calls, 1);

  resetChatSubjectFailures(cache);
  assert.equal(await ensureChatSubject(cache, sock, '111@g.us'), '');
  assert.equal(calls, 2);
});

test('numeric JID digits are not treated as a usable subject', async () => {
  const cache = makeCache();
  cache.contactBook.upsertChats([{ id: '999@g.us', name: '120363431605328449' }]);
  assert.equal(isUsableSubject('120363431605328449', '999@g.us'), false);

  const sock = { groupMetadata: async (jid) => ({ id: jid, subject: 'Gerçek Grup Adı' }) };
  assert.equal(await ensureChatSubject(cache, sock, '999@g.us'), 'Gerçek Grup Adı');
  assert.equal(resolveChatDisplay(cache, '999@g.us', '120363431605328449'), 'Gerçek Grup Adı');
});

test('resolveSenderName uses saved contact name for group participants', () => {
  const cache = makeCache();
  cache.contactBook.upsertAll([{ id: '905551234567@s.whatsapp.net', name: 'Ebru' }]);
  assert.equal(
    resolveSenderName(cache, '905551234567@s.whatsapp.net', 'Pushname', 'self@s.whatsapp.net', 'Sefa'),
    'Ebru',
  );
  assert.equal(
    resolveSenderName(cache, '999@lid', 'Pushname', 'self@s.whatsapp.net', 'Sefa'),
    'Pushname',
  );
  assert.equal(
    resolveSenderName(cache, 'self@s.whatsapp.net', '', 'self@s.whatsapp.net', 'Sefa'),
    'Sefa',
  );
});

test('numeric-only chat names get a readable label', () => {
  const cache = makeCache();
  assert.equal(
    resolveChatDisplay(cache, '109307035156543@lid', '109307035156543'),
    '109307035156543',
  );
  assert.equal(resolveChatDisplay(cache, '999@g.us', '999'), '999');
  assert.equal(resolveChatDisplay(cache, '888@newsletter', '888'), '888');
  assert.equal(
    resolveSenderName(cache, '232422272700658@lid', '', 'self@s.whatsapp.net', 'Sefa'),
    '232422272700658',
  );
  assert.equal(readableChatLabel('x@y.com', 'Ahmet'), 'Ahmet');
});

test('LID chats show the real phone number when the contact book has one', () => {
  const cache = makeCache();
  cache.contactBook.upsertAll([{
    id: '93815155236982@lid',
    jid: '905462020302@s.whatsapp.net',
    number: '905462020302',
  }]);
  assert.equal(
    resolveChatDisplay(cache, '93815155236982@lid', '93815155236982'),
    '905462020302',
  );
  assert.equal(
    resolveChatDisplay(cache, '777000@lid', '777000'),
    '777000',
  );
});

test('resolveDisplay treats broken cached values as placeholders', () => {
  const cache = makeCache();
  assert.equal(cache.contactBook.resolveDisplay('888@newsletter', '[object Object]'), '888');
  assert.equal(cache.contactBook.resolveDisplay('888@newsletter', 'undefined'), '888');
});

test('missingSubjectChats lists every group without a usable subject', () => {
  const cache = makeCache();
  cache.contactBook.upsertChats([{ id: 'known@g.us', name: 'Bilinen Grup' }]);
  assert.deepEqual(
    missingSubjectChats({
      chats: new Map([
        ['known@g.us', { id: 'known@g.us' }],
        ['unknown@g.us', { id: 'unknown@g.us' }],
        ['channel@newsletter', { id: 'channel@newsletter' }],
        ['person@s.whatsapp.net', { id: 'person@s.whatsapp.net' }],
      ]),
      contactBook: cache.contactBook,
    }),
    ['unknown@g.us', 'channel@newsletter'],
  );
});

test('resolveChatDisplay prefers learned subject over raw JID digits', () => {
  const cache = makeCache();
  cache.contactBook.upsertChats([{ id: '333@g.us', name: 'Aile Grubu' }]);

  assert.equal(resolveChatDisplay(cache, '333@g.us', '120363431605328449'), 'Aile Grubu');
  assert.equal(isSubjectJid('333@g.us'), true);
  assert.equal(isSubjectJid('120363431605328449@newsletter'), true);
  assert.equal(isSubjectJid('905551234567@s.whatsapp.net'), false);
});

test('displayChat applies the same custom name and label rules to every endpoint', () => {
  const cache = makeCache();
  cache.contactBook.upsertChats([{ id: 'grp@g.us', subject: 'Tam Grup Adı' }]);
  cache.contactBook.upsertAll([{ id: '93815155236982@lid', jid: '905462020302@s.whatsapp.net' }]);

  assert.equal(displayChat(cache, { id: 'grp@g.us', name: 'Grup' }), 'Tam Grup Adı');
  assert.equal(
    displayChat(cache, { id: '93815155236982@lid', name: 'Kayıtlı olmayan kişi · 93815155236982' }),
    '905462020302',
  );

  cache.customNames = new Map([['grp@g.us', 'Özel Ad']]);
  assert.equal(displayChat(cache, { id: 'grp@g.us', name: 'Tam Grup Adı' }), 'Özel Ad');
});

test('resolveSenderName keeps a pushname when a LID has no saved name', () => {
  const cache = makeCache();
  cache.contactBook.upsertAll([{ id: '93815155236982@lid', jid: '905462020302@s.whatsapp.net' }]);

  assert.equal(
    resolveSenderName(cache, '93815155236982@lid', 'Ahmet', 'self@s.whatsapp.net', 'Sefa'),
    'Ahmet',
  );
  assert.equal(
    resolveChatDisplay(cache, '93815155236982@lid', '93815155236982'),
    '905462020302',
  );
});

test('literal legacy placeholders are not reused as chat labels', () => {
  const cache = makeCache();
  assert.equal(resolveChatDisplay(cache, '120363@g.us', 'Grup'), '120363');
  assert.equal(
    resolveChatDisplay(cache, '109307@lid', 'Kayıtlı olmayan kişi · 555'),
    '109307',
  );
});

test('fillMissingChatSubjects stops at the deadline and leaves the rest for later', async () => {
  const cache = makeCache();
  const jids = ['a@g.us', 'b@g.us', 'c@g.us', 'd@g.us', 'e@g.us'];
  cache.chats = new Map(jids.map((id) => [id, { id, name: id }]));
  const subjects = ['Birinci', 'Ikinci', 'Ucuncu', 'Dorduncu', 'Besinci'];
  const sock = {
    groupMetadata: async (jid) => ({
      id: jid,
      subject: subjects[jids.indexOf(jid)],
    }),
  };
  let clock = 0;

  const result = await fillMissingChatSubjects({
    cache,
    sock,
    batchSize: 2,
    deadlineMs: 10,
    delay: async () => { clock = 20; },
    now: () => clock,
  });

  assert.equal(result.processed, 2);
  assert.equal(result.remaining, 3);
  assert.equal(cache.chats.get('a@g.us').name, 'Birinci');
  assert.equal(cache.chats.get('c@g.us').name, 'c@g.us');
});
