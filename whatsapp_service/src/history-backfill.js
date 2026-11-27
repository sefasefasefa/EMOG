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

/**
 * Tur bazlı on-demand geçmiş taraması. Her turda o anda aktif olan tüm
 * sohbetler için bir 100'lük chunk istenir; yeni mesaj gelmeyen sohbet
 * exhausted işaretlenir ve sonraki turlarda atlanır.
 */
async function runHistoryBackfill({
  sock,
  cache,
  state,
  buildRequest,
  waitForHistory,
  delay = async () => {},
  isActive = () => true,
  onStateChange = () => {},
  diag = () => {},
  options = {},
}) {
  const stats = { rounds: 0, chunks: 0, messages: 0, aborted: false };
  if (!sock || typeof sock.fetchMessageHistory !== 'function') return stats;

  const maxRounds = Number(options.maxRounds) || MAX_ROUNDS;
  const chunkDelay = Number.isFinite(options.chunkDelay)
    ? options.chunkDelay
    : CHUNK_DELAY_MS;

  for (let round = 0; round < maxRounds; round += 1) {
    if (!isActive()) {
      stats.aborted = true;
      break;
    }
    const chats = pendingChats(cache, state);
    if (!chats.length) break;
    let active = false;

    for (const jid of chats) {
      if (!isActive()) {
        stats.aborted = true;
        break;
      }
      try {
        const request = buildRequest(jid);
        // Waiter istekle aynı anda kurulur; messaging-history.set yanıtı
        // bu waiter'ı çözer, gelmezse timeout 0 döndürür.
        const waiter = waitForHistory(jid, HISTORY_WAIT_MS);
        await sock.fetchMessageHistory(
          request.count,
          request.key,
          request.timestamp,
        );
        const added = Number(await waiter) || 0;
        stats.chunks += 1;
        if (added > 0) {
          stats.messages += added;
          markChunk(state, jid, added);
          active = true;
        } else {
          markExhausted(state, jid);
        }
        diag('history_backfill_chunk', 'info', { chatJid: jid, added, round: round + 1 });
        onStateChange();
      } catch (error) {
        markExhausted(state, jid);
        diag('history_backfill_error', 'warn', { chatJid: jid, error: error.message });
        onStateChange();
      }
      await delay(chunkDelay);
    }

    state.rounds = round + 1;
    onStateChange();
    if (stats.aborted || !active) break;
  }

  if (!stats.aborted && !pendingChats(cache, state).length) {
    markCompleted(state);
    onStateChange();
  }
  return stats;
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
  runHistoryBackfill,
};
