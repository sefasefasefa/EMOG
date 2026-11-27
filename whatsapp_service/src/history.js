/** Geçmiş senkronizasyonu için saf istek/istatistik yardımcıları. */
const DEFAULT_HISTORY_COUNT = 50;
const MAX_HISTORY_COUNT = 500;

function buildHistoryRequest(input = {}) {
  const chatJid = String(input.chatJid || '').trim();
  if (!chatJid || !chatJid.includes('@')) {
    throw new Error('Geçerli bir sohbet JID gerekli');
  }
  const count = Math.max(
    1,
    Math.min(Number(input.count) || DEFAULT_HISTORY_COUNT, MAX_HISTORY_COUNT),
  );
  const id = String(input.oldestMsgId || '').trim();
  if (!id) throw new Error('En eski mesaj ID gerekli');
  const timestamp = Number(input.oldestMsgTimestamp) || 0;
  if (!Number.isFinite(timestamp) || timestamp <= 0) {
    throw new Error('En eski mesaj zamanı gerekli');
  }
  return {
    count,
    key: { remoteJid: chatJid, id, fromMe: Boolean(input.oldestMsgFromMe) },
    timestamp,
  };
}

function createHistoryStats() {
  return {
    batches: 0,
    chats: 0,
    messages: 0,
    contacts: 0,
    latest: false,
    lastSyncAt: null,
  };
}

function updateHistoryStats(stats, payload = {}, now = Date.now()) {
  return {
    batches: Number(stats.batches || 0) + 1,
    chats: Number(stats.chats || 0) + (Array.isArray(payload.chats) ? payload.chats.length : 0),
    messages: Number(stats.messages || 0) + (Array.isArray(payload.messages) ? payload.messages.length : 0),
    contacts: Number(stats.contacts || 0) + (Array.isArray(payload.contacts) ? payload.contacts.length : 0),
    latest: Boolean(stats.latest || payload.isLatest),
    lastSyncAt: now,
  };
}

module.exports = {
  DEFAULT_HISTORY_COUNT,
  MAX_HISTORY_COUNT,
  buildHistoryRequest,
  createHistoryStats,
  updateHistoryStats,
};
