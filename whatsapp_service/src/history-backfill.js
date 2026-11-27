'use strict';

/**
 * Telefondan eski mesajları tur bazlı çekmek için saf durum yardımcıları.
 * Soket/Django bağımlılığı yoktur; runner bu durumu index.js'ten alır.
 */

const CHUNK_SIZE = 100;
const CHUNK_DELAY_MS = 3000;
const HISTORY_WAIT_MS = 12000;
const MAX_ROUNDS = 200;
const BACKFILL_TTL_MS = 86400000;

function emptyChatState() {
  return { attempts: 0, lastAdded: 0, exhausted: false, lastRequestedAt: 0 };
}

function createBackfillState(saved = null) {
  const chats = {};
  for (const [jid, record] of Object.entries(saved?.chats || {})) {
    if (!jid || !record || typeof record !== 'object') continue;
    chats[String(jid)] = {
      attempts: Number(record.attempts) || 0,
      lastAdded: Number(record.lastAdded) || 0,
      exhausted: Boolean(record.exhausted),
      lastRequestedAt: Number(record.lastRequestedAt) || 0,
    };
  }
  return {
    chats,
    rounds: Number(saved?.rounds) || 0,
    completedAt: Number(saved?.completedAt) || null,
    updatedAt: Number(saved?.updatedAt) || null,
  };
}

function pendingChats(cache, state) {
  const withMessages = new Set();
  for (const msg of cache?.messages?.values() || []) {
    const jid = String(msg?.chat?.id || msg?.from || '');
    if (jid) withMessages.add(jid);
  }
  const result = [];
  for (const jid of withMessages) {
    if (state?.chats?.[jid]?.exhausted) continue;
    result.push(jid);
  }
  return result;
}

function markChunk(state, chatJid, added, now = Date.now()) {
  const jid = String(chatJid || '');
  const previous = state.chats[jid] || emptyChatState();
  state.chats[jid] = {
    ...previous,
    attempts: previous.attempts + 1,
    lastAdded: Number(added) || 0,
    exhausted: false,
    lastRequestedAt: Number(now) || 0,
  };
  state.updatedAt = Number(now) || 0;
  return state;
}

function markExhausted(state, chatJid, now = Date.now()) {
  const jid = String(chatJid || '');
  const previous = state.chats[jid] || emptyChatState();
  state.chats[jid] = {
    ...previous,
    exhausted: true,
    lastRequestedAt: Number(now) || 0,
  };
  state.updatedAt = Number(now) || 0;
  return state;
}

function markCompleted(state, now = Date.now()) {
  state.completedAt = Number(now) || 0;
  state.updatedAt = Number(now) || 0;
  return state;
}

function isExpired(state, now = Date.now()) {
  if (!state?.completedAt) return true;
  return Number(now) - Number(state.completedAt) >= BACKFILL_TTL_MS;
}

module.exports = {
  CHUNK_SIZE,
  CHUNK_DELAY_MS,
  HISTORY_WAIT_MS,
  MAX_ROUNDS,
  BACKFILL_TTL_MS,
  createBackfillState,
  pendingChats,
  markChunk,
  markExhausted,
  markCompleted,
  isExpired,
};
