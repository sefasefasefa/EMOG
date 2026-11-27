'use strict';

/**
 * Baileys 6.x does not expose a `sock.contacts` map. Saved contacts arrive via
 * `contacts.upsert`, `contacts.update` and `messaging-history.set` events, and
 * group subjects via `chats.*` / `groups.*` events. This module keeps a
 * per-user book built from those events so display names come from the phone's
 * address book instead of a sender's pushname or a raw JID.
 */

function digits(value) {
  return String(value || '').replace(/\D/g, '');
}

function isRawJid(value) {
  return /@(?:s\.whatsapp\.net|c\.us|lid|g\.us|broadcast|newsletter)$/.test(String(value || ''));
}

// Gruplar ve kanallar kisinin aksine "subject/name" alanina sahip sohbetlerdir.
// Tam gecmis senkronu kapaliyken bu isimler olaylarla gelmez; metadata'dan
// cekilip chatNames'a yazilmasi gerekir.
const SUBJECT_ERROR_TTL_MS = 10 * 60 * 1000;
const SUBJECT_REQUEST_TIMEOUT_MS = 5000;
const SUBJECT_FILL_DELAY_MS = 100;

function isSubjectJid(jid) {
  return /@(?:g\.us|newsletter)$/.test(String(jid || ''));
}

function subjectState(cache) {
  if (!cache.chatSubjectState) {
    cache.chatSubjectState = { pending: new Map(), failed: new Map() };
  }
  return cache.chatSubjectState;
}

function withTimeout(promise, ms) {
  let timer;
  const timeout = new Promise((resolve) => {
    timer = setTimeout(() => resolve(''), ms);
  });
  return Promise.race([Promise.resolve(promise), timeout]).finally(() => clearTimeout(timer));
}

// Baileys sürümlerinde kanal konusu bazen { text: '...' } nesnesi olarak gelir.
function subjectNameFrom(meta) {
  const candidates = [
    meta && meta.name,
    meta && meta.subject,
    meta && meta.thread_metadata && meta.thread_metadata.name,
  ];
  for (const value of candidates) {
    if (typeof value === 'string' && value.trim()) return value.trim();
    if (value && typeof value === 'object' && typeof value.text === 'string' && value.text.trim()) {
      return value.text.trim();
    }
  }
  return '';
}

function isUsableSubject(name, jid) {
  const value = String(name || '').trim();
  return Boolean(value)
    && value !== jid
    && !isRawJid(value)
    && value !== '[object Object]'
    && !/^\d+$/.test(value);
}

/**
 * Kişi etiketi: kayıtlı ad varsa o, yoksa LID kaydındaki gerçek telefon,
 * o da yoksa eldeki rakamlar. "Kayıtlı olmayan kişi ·" öneki artık kullanılmaz.
 */
function resolvePersonLabel(cache, jid, current) {
  const key = String(jid || '');
  const record = cache?.contactBook?.get?.(key) || null;
  const saved = String(record?.name || '').trim();
  if (saved) return saved;
  const realNumber = digits(record?.jid || record?.number || '');
  if (realNumber && key.endsWith('@lid')) return realNumber;
  const resolved = resolveDisplayName(cache, key, current);
  return /^\d+$/.test(String(resolved)) ? digits(resolved) : String(resolved);
}

/** Mesajı gönderen kişinin görünen adı: grup içinde participant, özel sohbette kişi. */
function resolveSenderName(cache, senderJid, pushname, selfJid, selfName) {
  const jid = String(senderJid || '');
  if (jid && String(selfJid || '') === jid) return String(selfName || 'Sen');
  const saved = String(cache?.contactBook?.get?.(jid)?.name || '').trim();
  if (saved) return saved;
  const liveName = String(pushname || '').trim();
  // Sohbet etiketinde kayıtlı olmayan kişinin numarası gösterilir; mesaj
  // gönderen adı ise telefonun anlık pushname'i varsa korunur.
  if (liveName && !isPlaceholder(liveName, jid) && !/^\d+$/.test(liveName)) return liveName;
  return readableChatLabel(jid, resolvePersonLabel(cache, jid, ''));
}

function isLegacyPlaceholderLabel(value) {
  const raw = String(value || '').trim();
  return raw === 'Grup' || raw === 'Kanal'
    || /^(?:Kayıtlı olmayan kişi|Kişi)\s*·/.test(raw);
}

function isPlaceholder(value, jid) {
  const raw = String(value || '').trim();
  if (!raw) return true;
  if (raw === '[object Object]' || raw === 'undefined' || raw === 'null') return true;
  if (isLegacyPlaceholderLabel(raw)) return true;
  if (raw === jid) return true;
  if (digits(raw) && digits(raw) === digits(jid)) return true;
  if (/^\d+$/.test(raw)) return true;
  return isRawJid(raw);
}

function aliasKeys(record) {
  const keys = new Set();
  for (const value of [record.id, record.jid, record.lid]) {
    if (value) keys.add(String(value));
  }
  const number = digits(record.jid || record.id);
  if (number) keys.add(number);
  return Array.from(keys);
}

function mergeRecord(target, source) {
  for (const field of ['id', 'jid', 'lid', 'name', 'pushname', 'number', 'imgUrl', 'status', 'isBusiness', 'isEnterprise']) {
    const value = source[field];
    if (value === undefined || value === null || value === '') continue;
    // A saved name is authoritative; never replace it with a pushname.
    if (field === 'name' && target.name && source.__fromMessage) continue;
    if (field === 'pushname' && target.pushname && !source.__fromMessage) continue;
    target[field] = value;
  }
  return target;
}

class ContactBook {
  constructor() {
    this.byAlias = new Map();
    this.chatNames = new Map();
  }

  get(jid) {
    if (!jid) return null;
    return this.byAlias.get(String(jid)) || null;
  }

  _register(record) {
    for (const alias of aliasKeys(record)) {
      const existing = this.byAlias.get(alias);
      // When two records collide on an alias, prefer the one with a saved name.
      if (existing && existing !== record && existing.name && !record.name) continue;
      this.byAlias.set(alias, record);
    }
  }

  _findOrCreate(contact) {
    for (const alias of aliasKeys(contact)) {
      const existing = this.byAlias.get(alias);
      if (existing) return existing;
    }
    const record = {};
    this._register(record);
    return record;
  }

  upsertAll(contacts) {
    for (const contact of contacts || []) {
      if (!contact || !contact.id) continue;
      const record = this._findOrCreate(contact);
      mergeRecord(record, {
        id: contact.id,
        jid: contact.jid,
        lid: contact.lid,
        name: contact.name,
        pushname: contact.notify,
        number: digits(contact.jid || contact.id),
        imgUrl: contact.imgUrl,
        status: contact.status,
      });
      this._register(record);
    }
  }

  updateAll(updates) {
    for (const update of updates || []) {
      if (!update || !update.id) continue;
      const record = this._findOrCreate(update);
      mergeRecord(record, {
        id: update.id,
        jid: update.jid,
        lid: update.lid,
        name: update.name,
        pushname: update.notify,
        number: digits(update.jid || update.id),
        imgUrl: update.imgUrl,
        status: update.status,
      });
      this._register(record);
    }
  }

  learnFromMessage(jid, pushname) {
    if (!jid) return;
    const record = this._findOrCreate({ id: jid });
    if (pushname) mergeRecord(record, { pushname, __fromMessage: true });
    this._register(record);
  }

  resolveDisplay(jid, current) {
    const record = this.get(jid);
    const saved = String((record && record.name) || '').trim();
    if (saved) return saved;
    if (!isPlaceholder(current, jid)) return String(current).trim();
    if (record && record.pushname) return record.pushname;
    return digits(jid) || String(jid || '');
  }

  list() {
    return Array.from(new Set(this.byAlias.values()));
  }

  // --- group / chat subjects ------------------------------------------------

  upsertChats(chats) {
    for (const chat of chats || []) {
      if (!chat || !chat.id) continue;
      const name = chat.name || chat.subject;
      if (name) this.chatNames.set(String(chat.id), String(name));
    }
  }

  updateChats(updates) {
    for (const update of updates || []) {
      if (!update || !update.id) continue;
      const name = update.name || update.subject;
      if (name) this.chatNames.set(String(update.id), String(name));
    }
  }

  getChatName(jid) {
    return jid ? (this.chatNames.get(String(jid)) || '') : '';
  }
}

/**
 * Get a group/channel display name when history sync is disabled.
 *
 * Baileys only delivers subjects via messaging-history.set / chats.* /
 * groups.* events. When `syncFullHistory` is off those events may never fire,
 * so we fetch the subject once from the socket and remember it in chatNames.
 * Failures are negative-cached to avoid an API call for every message.
 */
async function ensureChatSubject(cache, sock, jid) {
  const key = String(jid || '');
  const book = cache && cache.contactBook;
  if (!key || !sock || !book || !isSubjectJid(key)) return '';

  const known = book.getChatName(key);
  if (isUsableSubject(known, key)) return known;

  const state = subjectState(cache);
  if ((state.failed.get(key) || 0) > Date.now()) return '';
  if (state.pending.has(key)) return state.pending.get(key);

  const task = (async () => {
    try {
      let meta;
      if (key.endsWith('@newsletter')) {
        meta = await withTimeout(sock.newsletterMetadata('jid', key), SUBJECT_REQUEST_TIMEOUT_MS);
      } else {
        meta = await withTimeout(sock.groupMetadata(key), SUBJECT_REQUEST_TIMEOUT_MS);
      }
      const name = subjectNameFrom(meta);
      if (isUsableSubject(name, key)) {
        book.upsertChats([{ id: key, name }]);
        state.failed.delete(key);
        return name;
      }
    } catch (error) {
      console.error(`[subject] ${key}: ${error.message}`);
    }
    state.failed.set(key, Date.now() + SUBJECT_ERROR_TTL_MS);
    return '';
  })();

  state.pending.set(key, task);
  try {
    return await task;
  } finally {
    state.pending.delete(key);
  }
}

/** Konusu cache'de olmayan tüm grup/kanal sohbetlerini döndürür (limit yok). */
function missingSubjectChats(cache) {
  const result = [];
  for (const chat of cache?.chats?.values() || []) {
    const jid = String(chat?.id || '');
    if (!isSubjectJid(jid)) continue;
    if (isUsableSubject(cache?.contactBook?.getChatName?.(jid), jid)) continue;
    result.push(jid);
  }
  return result;
}

/**
 * Eksik konuları partiler halinde doldurur. `deadlineMs` verilirse o noktada
 * durur ve kalan sohbetleri arka plan çalıştırmasına bırakır.
 */
async function fillMissingChatSubjects({
  cache,
  sock,
  batchSize = 5,
  deadlineMs = Infinity,
  delay = async () => {},
  now = Date.now,
}) {
  const missing = missingSubjectChats(cache);
  const size = Math.max(1, Number(batchSize) || 5);
  let processed = 0;

  for (let i = 0; i < missing.length; i += size) {
    if (now() >= deadlineMs) break;
    const batch = missing.slice(i, i + size);
    await Promise.all(batch.map((jid) => ensureChatSubject(cache, sock, jid)));
    processed += batch.length;
    if (i + size < missing.length) await delay(SUBJECT_FILL_DELAY_MS);
  }

  for (const jid of missing.slice(0, processed)) {
    const chat = cache?.chats?.get?.(jid);
    const name = cache?.contactBook?.getChatName?.(jid);
    if (chat && name && chat.name !== name) chat.name = name;
  }
  return { processed, remaining: missingSubjectChats(cache).length };
}

/** Yeniden baglaninca basarisiz metadata denemelerini tekrar etmeye izin ver. */
function resetChatSubjectFailures(cache) {
  if (cache && cache.chatSubjectState) cache.chatSubjectState.failed.clear();
}

function createContactBook() {
  return new ContactBook();
}

/** Register Baileys listeners that keep the contact book up to date. */
function attachContactSync(sock, userId, cache) {
  const book = cache.contactBook;
  if (!sock || !sock.ev || !book) return;
  sock.ev.on('contacts.upsert', (contacts) => book.upsertAll(contacts));
  sock.ev.on('contacts.update', (updates) => book.updateAll(updates));
  sock.ev.on('messaging-history.set', (payload) => {
    book.upsertAll(payload && payload.contacts);
    book.upsertChats(payload && payload.chats);
  });
  sock.ev.on('chats.upsert', (chats) => book.upsertChats(chats));
  sock.ev.on('chats.update', (updates) => book.updateChats(updates));
  sock.ev.on('groups.upsert', (groups) => book.upsertChats(groups));
  sock.ev.on('groups.update', (updates) => book.updateChats(updates));
}

/** Chat display name helper used by GET /api/chats. */
function resolveDisplayName(cache, jid, current) {
  return cache.contactBook.resolveDisplay(jid, current);
}

function readableChatLabel(jid, value) {
  const key = String(jid || '');
  const raw = String(value || '').trim();
  const name = isLegacyPlaceholderLabel(raw) ? '' : raw;
  if (!name) return digits(key);
  if (!/^\d+$/.test(name)) return name;
  if (isSubjectJid(key)) return digits(key) || name;
  return digits(name);
}

/** Chat display name helper that also honours learned group/channel subjects. */
function resolveChatDisplay(cache, jid, current) {
  const key = String(jid || '');
  const known = cache && cache.contactBook && cache.contactBook.getChatName(key);
  if (isUsableSubject(known, key)) return known;
  if (isSubjectJid(key)) return readableChatLabel(key, current);
  return resolvePersonLabel(cache, key, current);
}

/** /api/chats ve /api/search için tek etiket kaynağı. */
function displayChat(cache, chat) {
  const jid = String(chat?.id || '');
  return (cache?.customNames && cache.customNames.get(jid))
    || resolveChatDisplay(cache, jid, chat?.name);
}

/** Contact list used by GET /api/contacts. */
function collectContacts(cache) {
  const seen = new Set();
  const contacts = [];

  const add = (record) => {
    const id = record.id || record.jid || record.lid;
    if (!id || seen.has(String(id))) return;
    seen.add(String(id));
    for (const alias of aliasKeys(record)) seen.add(alias);
    contacts.push({
      id: String(id),
      jid: record.jid || '',
      lid: record.lid || '',
      number: record.number || digits(record.jid || record.id),
      name: record.name || record.pushname || digits(record.id) || String(id),
      pushname: record.pushname || '',
      isBusiness: Boolean(record.isBusiness),
      isEnterprise: Boolean(record.isEnterprise),
      profilePicUrl: record.imgUrl || '',
      status: record.status || '',
    });
  };

  for (const record of cache.contactBook.list()) add(record);
  // Mesajlardan öğrenilmiş, henüz kişi defterine girmemiş kayıtlar.
  for (const [jid, contact] of cache.contacts || []) {
    if (seen.has(String(jid))) continue;
    add({
      id: contact.id || jid,
      name: contact.name,
      pushname: contact.pushname,
      number: contact.number || digits(jid),
    });
  }
  return contacts;
}

module.exports = {
  ContactBook,
  createContactBook,
  attachContactSync,
  isUsableSubject,
  readableChatLabel,
  resolvePersonLabel,
  resolveSenderName,
  resolveDisplayName,
  resolveChatDisplay,
  displayChat,
  ensureChatSubject,
  missingSubjectChats,
  fillMissingChatSubjects,
  resetChatSubjectFailures,
  isSubjectJid,
  collectContacts,
  isPlaceholder,
  digits,
};
