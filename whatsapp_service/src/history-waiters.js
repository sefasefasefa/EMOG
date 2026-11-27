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

module.exports = {
  createHistoryWaiterRegistry,
  resolveHistoryWaiters,
  resolveWaitersFromPayload,
};
