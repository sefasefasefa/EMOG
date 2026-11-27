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
  return {
    attempts: 0,
    lastAdded: 0,
    exhausted: false,
    lastRequestedAt: 0,
    failures: 0,
    reason: null,
  };
}

function createBackfillState(saved = null) {
  const chats = {};
  let migratedLegacy = false;
  for (const [jid, record] of Object.entries(saved?.chats || {})) {
    if (!jid || !record || typeof record !== 'object') continue;
    const reason = typeof record.reason === 'string' && record.reason
      ? record.reason
      : null;
    // Eski sürüm timeout/hatayı "yok" sayıp exhausted yazıyordu. Sebep
    // kaydı olmayan bu işaretlemeleri yeniden deneyecek şekilde göç et.
    const legacyExhausted = Boolean(record.exhausted) && reason !== 'empty';
    if (legacyExhausted) migratedLegacy = true;
    const exhausted = Boolean(record.exhausted) && reason === 'empty';
    chats[String(jid)] = {
      attempts: Number(record.attempts) || 0,
      lastAdded: Number(record.lastAdded) || 0,
      exhausted,
      lastRequestedAt: Number(record.lastRequestedAt) || 0,
      failures: Number(record.failures) || 0,
      reason,
    };
  }
  // Eski kaydın 24 saatlik kilidi korunursa göç edilen sohbetler hiç
  // taranamaz; migrated pending chats must be able to run again.
  const completedAt = migratedLegacy ? null : (Number(saved?.completedAt) || null);
  return {
    chats,
    rounds: Number(saved?.rounds) || 0,
    completedAt,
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
    failures: 0,
    reason: null,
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
    reason: 'empty',
    lastRequestedAt: Number(now) || 0,
  };
  state.updatedAt = Number(now) || 0;
  return state;
}

function markFailed(state, chatJid, reason, now = Date.now()) {
  const jid = String(chatJid || '');
  const previous = state.chats[jid] || emptyChatState();
  state.chats[jid] = {
    ...previous,
    exhausted: false,
    failures: previous.failures + 1,
    reason: String(reason || 'failed'),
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

/** İlk history sync/chat resync gelmeden taramaya başlamak 24 saatlik kilide yol açar. */
function hasBackfillEvidence(cache, historyStats) {
  if ((cache?.messages?.size || 0) > 0) return true;
  return Number(historyStats?.batches || 0) > 0;
}

/**
 * Tur bazlı on-demand geçmiş taraması. Her turda o anda aktif olan tüm
 * sohbetler için bir 100'lük chunk istenir. Yalnızca yanıtı gerçekten gelen
 * ve boş olan sohbet exhausted sayılır; timeout/hata sohbeti bir sonraki
 * çalıştırmaya bırakır.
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
  cancelWaiter = () => false,
  options = {},
}) {
  const stats = { rounds: 0, chunks: 0, messages: 0, aborted: false, completed: false };
  if (!sock || typeof sock.fetchMessageHistory !== 'function') return stats;

  const maxRounds = Number(options.maxRounds) || MAX_ROUNDS;
  const chunkDelay = Number.isFinite(options.chunkDelay)
    ? options.chunkDelay
    : CHUNK_DELAY_MS;
  let processed = 0;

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
      let waiter;
      try {
        const request = buildRequest(jid);
        // Waiter istekle aynı anda kurulur; messaging-history.set yanıtı
        // bu waiter'ı çözer, gelmezse { answered: false } döndürür.
        waiter = Promise.resolve(waitForHistory(jid, HISTORY_WAIT_MS));
        await sock.fetchMessageHistory(
          request.count,
          request.key,
          request.timestamp,
        );
        const reply = await waiter;
        const added = reply?.answered ? (Number(reply.added) || 0) : 0;
        stats.chunks += 1;
        processed += 1;
        if (added > 0) {
          stats.messages += added;
          markChunk(state, jid, added);
          active = true;
        } else if (reply?.answered) {
          markExhausted(state, jid);
        } else {
          markFailed(state, jid, 'timeout');
          diag('history_backfill_timeout', 'warn', { chatJid: jid, round: round + 1 });
        }
        diag('history_backfill_chunk', 'info', { chatJid: jid, added, answered: Boolean(reply?.answered), round: round + 1 });
        onStateChange();
      } catch (error) {
        cancelWaiter(jid);
        markFailed(state, jid, 'error');
        diag('history_backfill_error', 'warn', { chatJid: jid, error: error.message });
        onStateChange();
      }
      await delay(chunkDelay);
    }

    stats.rounds = round + 1;
    state.rounds = stats.rounds;
    onStateChange();
    if (stats.aborted || !active) break;
  }

  // Boş cache ile başlanırsa hiçbir sohbet işlenmedi; 24 saatlik kilit
  // yalnızca gerçekten biten taramalarda kurulur.
  if (!stats.aborted && processed > 0 && !pendingChats(cache, state).length) {
    markCompleted(state);
    stats.completed = true;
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
  markFailed,
  markCompleted,
  isExpired,
  hasBackfillEvidence,
  runHistoryBackfill,
};
