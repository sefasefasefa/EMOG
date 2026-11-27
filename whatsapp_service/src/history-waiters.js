'use strict';

/**
 * on-demand geçmiş isteği ile messaging-history.set yanıtı arasındaki
 * eşleştirmeyi yönetir. Her sohbet için tek bekleyici tutulur.
 */

function createHistoryWaiterRegistry() {
  const waiters = new Map();

  function wait(chatJid, timeoutMs = 12000) {
    const jid = String(chatJid || '');
    return new Promise((resolve) => {
      const previous = waiters.get(jid);
      if (previous) {
        clearTimeout(previous.timer);
        previous.resolve(0);
      }
      const timer = setTimeout(() => {
        if (waiters.get(jid)?.timer === timer) waiters.delete(jid);
        resolve(0);
      }, Number(timeoutMs) || 12000);
      waiters.set(jid, { resolve, timer });
    });
  }

  function resolve(chatJid, added = 0) {
    const jid = String(chatJid || '');
    const waiter = waiters.get(jid);
    if (!waiter) return false;
    clearTimeout(waiter.timer);
    waiters.delete(jid);
    waiter.resolve(Number(added) || 0);
    return true;
  }

  function cancelAll() {
    for (const waiter of waiters.values()) {
      clearTimeout(waiter.timer);
      waiter.resolve(0);
    }
    waiters.clear();
  }

  return { waiters, wait, resolve, cancelAll };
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
