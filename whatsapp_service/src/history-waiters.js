'use strict';

/**
 * on-demand geçmiş isteği ile messaging-history.set yanıtı arasındaki
 * eşleştirmeyi yönetir. Her sohbet için tek bekleyici tutulur.
 *
 * Bekleyici yanıtı `{ answered, added }` döndürür: timeout/iptal ile
 * "gerçekten boş yanıt" birbirinden ayırt edilebilir.
 */

function unanswered() {
  return { answered: false, added: 0 };
}

function createHistoryWaiterRegistry() {
  const waiters = new Map();

  function settle(jid, value) {
    const waiter = waiters.get(jid);
    if (!waiter) return false;
    clearTimeout(waiter.timer);
    waiters.delete(jid);
    waiter.resolve(value);
    return true;
  }

  function wait(chatJid, timeoutMs = 12000) {
    const jid = String(chatJid || '');
    return new Promise((resolve) => {
      settle(jid, unanswered());
      const timer = setTimeout(() => {
        if (waiters.get(jid)?.timer === timer) waiters.delete(jid);
        resolve(unanswered());
      }, Number(timeoutMs) || 12000);
      waiters.set(jid, { resolve, timer });
    });
  }

  function resolve(chatJid, added = 0) {
    return settle(String(chatJid || ''), { answered: true, added: Number(added) || 0 });
  }

  function cancel(chatJid) {
    return settle(String(chatJid || ''), unanswered());
  }

  function cancelAll() {
    for (const jid of Array.from(waiters.keys())) cancel(jid);
  }

  return { waiters, wait, resolve, cancel, cancelAll };
}

function resolveHistoryWaiters(registry, chatJid, added = 0) {
  return registry.resolve(chatJid, added);
}

/** Gelen history paketindeki yeni mesajları sohbete göre waiter'lara dağıtır. */
function resolveWaitersFromPayload(registry, messages) {
  const counts = new Map();
  for (const msg of messages || []) {
    const jid = String(msg?.chat?.id || msg?.from || '');
    if (!jid) continue;
    counts.set(jid, (counts.get(jid) || 0) + 1);
  }
  const resolved = {};
  for (const [jid, count] of counts) {
    if (registry.resolve(jid, count)) resolved[jid] = count;
  }
  return resolved;
}

/** Ham history paketindeki sohbet JID'leri; yeni eklenenlerden bağımsız. */
function payloadChatJids(payload) {
  const jids = new Set();
  for (const msg of payload?.messages || []) {
    const jid = String(msg?.key?.remoteJid || msg?.chat?.id || msg?.from || '');
    if (jid) jids.add(jid);
  }
  return jids;
}

/**
 * Bir history yanıtını bekleyiciye eşleştirir.
 *
 * Yeni mesajlar sohbet bazında sayılır. On-demand yanıtında mesaj yoksa veya
 * yalnızca zaten bilinen mesajlar geldiyse, istenen sohbet için "boş" yanıt
 * onaylanır. Başka bir sohbetin mesajı bekleyiciyi asla boş yanıtla kapatmaz.
 */
function resolveWaitersFromHistoryPayload(registry, payload, newMessages = []) {
  const resolved = resolveWaitersFromPayload(registry, newMessages);
  const onDemand = Number(payload?.syncType) === 3 || Boolean(payload?.peerDataRequestSessionId);
  if (!onDemand) return resolved;

  const payloadJids = payloadChatJids(payload);
  for (const jid of Array.from(registry.waiters.keys())) {
    if (Object.prototype.hasOwnProperty.call(resolved, jid)) continue;
    if (payloadJids.size === 0 || payloadJids.has(jid)) {
      if (registry.resolve(jid, 0)) resolved[jid] = 0;
    }
  }
  return resolved;
}

module.exports = {
  createHistoryWaiterRegistry,
  resolveHistoryWaiters,
  resolveWaitersFromPayload,
  resolveWaitersFromHistoryPayload,
};
