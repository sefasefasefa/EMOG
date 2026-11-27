'use strict';

/**
 * Sohbet listesi yalnızca son sohbetleri (app-state) içerebilir. Geçmiş
 * mesajları olan ama listede olmayan sohbetleri de görünür kılmak için
 * mesaj cache'inden sohbet kayıtları türetir.
 */

function isIgnoredJid(jid) {
  return !jid || jid === 'status@broadcast' || String(jid).includes('broadcast');
}

function syncChatsFromMessages(chats, messages) {
  let added = 0;
  for (const msg of messages || []) {
    const jid = String(msg?.chat?.id || msg?.from || '');
    if (isIgnoredJid(jid)) continue;

    let chat = chats.get(jid);
    if (!chat) {
      chat = {
        id: jid,
        name: String(msg?.chat?.name || msg?.contact?.name || ''),
        isGroup: Boolean(msg?.chat?.isGroup || /@(g\.us|newsletter)$/.test(jid)),
        unreadCount: 0,
        lastMessage: null,
      };
      chats.set(jid, chat);
      added += 1;
    }

    const timestamp = Number(msg?.timestamp || 0);
    if (!chat.name && msg?.chat?.name) chat.name = String(msg.chat.name);
    if (timestamp > Number(chat.lastMessage?.timestamp || 0)) {
      chat.lastMessage = {
        body: String(msg?.body || (msg?.hasMedia ? '📎 Medya' : '')),
        fromMe: Boolean(msg?.fromMe),
        timestamp,
      };
    }
  }
  return added;
}

function oldestMessageForChat(messages, chatJid) {
  let oldest = null;
  for (const msg of messages || []) {
    const jid = String(msg?.chat?.id || msg?.from || '');
    if (jid !== chatJid) continue;
    if (!oldest || Number(msg?.timestamp || 0) < Number(oldest.timestamp || 0)) {
      oldest = msg;
    }
  }
  return oldest;
}

module.exports = {
  isIgnoredJid,
  syncChatsFromMessages,
  oldestMessageForChat,
};
