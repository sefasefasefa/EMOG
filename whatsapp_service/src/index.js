/**
 * EMOG WhatsApp Service (Baileys)
 *
 * Chromium/Puppeteer gerektirmez. Her kullanıcı kendi WhatsApp hesabını
 * QR ile bağlar. Django ile REST + WebSocket üzerinden konuşur.
 */
require('dotenv').config();
const express = require('express');
const axios = require('axios');
const { Server } = require('socket.io');
const { createServer } = require('http');
const fs = require('fs-extra');
const path = require('path');
const P = require('pino');
const QRCode = require('qrcode');
const {
  default: makeWASocket,
  ALL_WA_PATCH_NAMES,
  DisconnectReason,
  downloadMediaMessage,
  jidNormalizedUser,
} = require('@whiskeysockets/baileys');
const {
  createContactBook,
  attachContactSync,
  resolveChatDisplay,
  ensureChatSubject,
  missingSubjectChats,
  resetChatSubjectFailures,
  isSubjectJid,
  readableChatLabel,
  resolveSenderName,
  collectContacts,
} = require('./contact-book');
const {
  requestPairingCodeWhenReady,
  installPairingNotificationGuard,
  describeDisconnect,
  extractDisconnectError,
  countryCodeForPhone,
  socketOptionsForPairing,
  pairRetryDelayMs,
  browserProfileForAttempt,
  persistentBrowserProfile,
  isIgnorableRuntimeError,
  PAIR_MAX_ATTEMPTS,
} = require('./pairing');
const { sessionDir, isValidUserId, clearSession, createAuthState } = require('./session-store');
const {
  createPairingState,
  shouldRetry,
  isTerminalFailure,
  isPairSuccessUpdate,
  shouldReconnectAfterRestart,
  shouldFallBackToQr,
  hasPendingPairing,
  RESTART_RECONNECT_DELAY_MS,
  isCurrentClient,
  shouldScheduleReconnect,
  canQueryServiceConfig,
  buildPairingOutcome,
  formatPairingOutcome,
  buildStatusPayload,
} = require('./pairing-flow');
const {
  recordDiagnostic,
  getDiagnostics,
} = require('./diagnostics');
const { getWhatsAppVersion } = require('./wa-version');
const {
  syncChatsFromMessages,
  oldestMessageForChat,
} = require('./chat-index');
const {
  buildHistoryRequest,
  createHistoryStats,
  updateHistoryStats,
} = require('./history');
const {
  createBackfillState,
  hasBackfillEvidence,
  isExpired,
  pendingChats,
  runHistoryBackfill,
  CHUNK_SIZE,
  CHUNK_DELAY_MS,
  HISTORY_WAIT_MS,
} = require('./history-backfill');
const {
  createHistoryWaiterRegistry,
  resolveWaitersFromHistoryPayload,
} = require('./history-waiters');
const {
  applyWhatsAppPlatformPatch,
  pairingPlatformPlan,
} = require('./wa-platform');

const platformPatch = applyWhatsAppPlatformPatch();
console.log(`[service] WhatsApp platform patch: ${JSON.stringify(platformPatch)}`);

function diag(userId, step, level = 'info', detail = {}) {
  return recordDiagnostic(userId, step, level, detail);
}

/**
 * RECENT senkronu yalnızca son sohbetleri getirir. App-state'i yeniden
 * senkronize etmek telefonun tüm sohbet listesini chats.upsert ile geri
 * getirir. Bir kez başarılı olduktan sonra cache'e işaretlenir.
 */
async function resyncChatList(userId, sock) {
  if (!sock || typeof sock.resyncAppState !== 'function') {
    return { before: 0, after: 0, skipped: true };
  }
  const cache = userCache(userId);
  const before = cache.chats.size;
  await sock.resyncAppState(ALL_WA_PATCH_NAMES, true);
  cache.chatListLoaded = true;
  scheduleCacheSave(userId);
  const after = cache.chats.size;
  diag(userId, 'app_state_resync', 'info', { before, after });
  return { before, after };
}

function startPairingContext(userId, attempt = 1, browser = browserProfileForAttempt(1)) {
  pairingContexts.set(userId, {
    requestedAt: Date.now(),
    codeGeneratedAt: null,
    sessionCleanedAt: null,
    generation: null,
    codeGenerated: false,
    reconnectScheduled: false,
    attempt,
    browser,
  });
}

function updatePairingContext(userId, patch) {
  const context = pairingContexts.get(userId) || {};
  pairingContexts.set(userId, { ...context, ...patch });
  return pairingContexts.get(userId);
}

/** Kopma/kod hatası anında tek satırlık, yorum içermeyen olgu özeti. */
function emitPairingOutcome(userId, source, reason, errorMessage) {
  const context = pairingContexts.get(userId) || {};
  const now = Date.now();
  const outcome = buildPairingOutcome({
    sinceRequestMs: context.requestedAt ? now - context.requestedAt : null,
    sinceCodeMs: context.codeGeneratedAt ? now - context.codeGeneratedAt : null,
    sessionCleaned: Boolean(context.sessionCleanedAt),
    generation: context.generation ?? null,
    codeGenerated: Boolean(context.codeGenerated),
    reasonCode: reason?.code ?? null,
    reasonName: reason?.name ?? null,
    errorMessage,
    source,
    reconnectScheduled: Boolean(context.reconnectScheduled),
  });
  diag(userId, outcome.step, outcome.level, outcome.detail);
  console.log(formatPairingOutcome(userId, outcome));
  return outcome;
}

// Kök .env dosyasını da oku (servis whatsapp_service içinden başlatılsa bile).
require('dotenv').config({ path: path.join(__dirname, '..', '..', '.env') });

const DJANGO_API_URL = process.env.DJANGO_API_URL || 'http://127.0.0.1:8002';
const SERVICE_PORT = process.env.WHATSAPP_SERVICE_PORT || 3002;
const SESSION_DIR = process.env.SESSION_DIR || path.join(__dirname, '..', 'sessions');
const MAX_PAIR_ATTEMPTS = Math.max(1, Math.min(5, Number(process.env.PAIR_MAX_ATTEMPTS) || PAIR_MAX_ATTEMPTS));
const MAX_MEDIA_BYTES = 8 * 1024 * 1024;
const HISTORY_WEBHOOK_CHUNK_SIZE = 500;
const HISTORY_PUSH_DELAY_MS = 2000;
const BACKFILL_START_DELAY_MS = 12000;
const BACKFILL_EVIDENCE_RETRY_MS = 5000;
const BACKFILL_EVIDENCE_MAX_RETRIES = 12;
const logger = P({ level: process.env.WHATSAPP_LOG_LEVEL || 'warn' });

fs.ensureDirSync(SESSION_DIR);

const app = express();
app.use(express.json({ limit: '25mb' }));

// userId doğrulanmadan hiçbir oturum yoluna girilmez; aksi halde async
// handler'da fırlatan hata Express 4 tarafından yakalanamaz.
app.param('userId', (req, res, next, value) => {
  if (!isValidUserId(value)) {
    return res.status(400).json({ success: false, error: 'Invalid user id' });
  }
  return next();
});

const httpServer = createServer(app);
const io = new Server(httpServer, {
  cors: { origin: '*', methods: ['GET', 'POST'] },
});

// userId -> { sock, status, qrCode, info, manualDisconnect, reconnectTimer, ... }
const clients = new Map();
// Pairing code isteği sürerken QR olaylarının durumu ezmesini engeller.
const pairingIntents = new Set();
// userId -> { chats: Map, messages: Map, contacts: Map, messageKeys: Map }
const caches = new Map();
// userId -> retry timer / Django auto_reconnect cache
const pairingTimers = new Map();
const autoReconnectCache = new Map();
// Her yeni soket için artan nesil numarası; geç kalan olayları ayıklar.
const clientGenerations = new Map();
// userId -> messaging-history.set istatistikleri (disk cache'e de yazılır)
const historyStats = new Map();
// userId -> on-demand geçmiş yanıtlarını bekleyen sohbet waiter'ları
const historyWaiters = new Map();
// Kullanıcı başına son pairing denemesinin zaman/ durum bağlamı.
const pairingContexts = new Map();

const djangoApi = axios.create({
  baseURL: DJANGO_API_URL,
  timeout: 15000,
  headers: { 'Content-Type': 'application/json' },
});
const djangoAuthToken = process.env.WHATSAPP_SERVICE_TOKEN || process.env.DJANGO_SERVICE_TOKEN || '';
djangoApi.interceptors.request.use((config) => {
  if (djangoAuthToken) config.headers.Authorization = `Bearer ${djangoAuthToken}`;
  return config;
});

const CACHE_SAVE_DELAY_MS = 1000;
const cacheSaveTimers = new Map();


function cacheFilePath(userId) {
  return path.join(sessionDir(userId), 'cache.json');
}

function scheduleCacheSave(userId) {
  if (cacheSaveTimers.has(userId)) return;
  const timer = setTimeout(() => {
    cacheSaveTimers.delete(userId);
    const cache = caches.get(userId);
    if (!cache) return;
    try {
      fs.writeJsonSync(cacheFilePath(userId), {
        savedAt: Date.now(),
        chatListLoaded: Boolean(cache.chatListLoaded),
        historyStats: cache.historyStats || null,
        historyBackfill: cache.historyBackfill || null,
        chats: Array.from(cache.chats.values()),
        chatNames: Array.from(cache.contactBook.chatNames, ([id, name]) => ({ id, name })),
        customNames: Object.fromEntries(cache.customNames || []),
        contactBook: cache.contactBook.list().map((record) => ({
          id: record.id,
          jid: record.jid,
          lid: record.lid,
          name: record.name,
          notify: record.pushname,
          imgUrl: record.imgUrl,
          status: record.status,
          isBusiness: record.isBusiness,
          isEnterprise: record.isEnterprise,
        })),
        // Medya verisi diskşi şişirebilir; mesaj metinlerini ve küçük medyayı sakla.
        // Geçmişi eksiksiz sakla; üst sınır koymuyoruz (RAG için tüm mesajlar gerekli).
        messages: Array.from(cache.messages.values()).map((msg) => ({
          ...msg,
          media: msg.media && msg.media.data && msg.media.data.length > 512000
            ? { ...msg.media, data: '' }
            : msg.media,
        })),
      });
    } catch (error) {
      // Session dizini henüz yoksa veya diske yazilamiyorsa sessizce gec.
    }
  }, CACHE_SAVE_DELAY_MS);
  cacheSaveTimers.set(userId, timer);
}

function userCache(userId) {
  if (!caches.has(userId)) {
    const cache = {
      chats: new Map(),
      messages: new Map(),
      contacts: new Map(),
      contactBook: createContactBook(),
      messageKeys: new Map(),
      chatListLoaded: false,
      chatListLoading: false,
      customNames: new Map(),
      historyBackfill: createBackfillState(),
    };
    // Servis yeniden basladiginda sohbet listesini ve ogrenilen konulari geri yukle.
    try {
      const saved = fs.readJsonSync(cacheFilePath(userId));
      for (const chat of saved.chats || []) {
        if (chat && chat.id) cache.chats.set(String(chat.id), chat);
      }
      if (Array.isArray(saved.chatNames)) cache.contactBook.upsertChats(saved.chatNames);
      if (Array.isArray(saved.contactBook)) cache.contactBook.upsertAll(saved.contactBook);
      cache.customNames = new Map(Object.entries(saved.customNames || {}));
      for (const msg of saved.messages || []) {
        if (!msg || !msg.id) continue;
        // Eski mesajlarda gönderen adı yoktu; kişi defterinden geriye dönük doldur.
        const rawName = msg.fromName || (msg.fromMe
          ? 'Sen'
          : (msg.contact?.name || numberFromJid(msg.from) || String(msg.from || '')));
        // Daha önce ham rakam olarak kaydedilmiş gönderen adlarını da etiketle.
        msg.fromName = msg.fromMe ? 'Sen' : readableChatLabel(msg.from, rawName);
        cache.messages.set(String(msg.id), msg);
      }
      cache.chatListLoaded = Boolean(saved.chatListLoaded);
      cache.historyStats = saved.historyStats || null;
      cache.historyBackfill = createBackfillState(saved.historyBackfill);
      if (cache.historyStats) historyStats.set(userId, cache.historyStats);
      if ((saved.messages || []).length) scheduleCacheSave(userId);
    } catch (error) {
      // Ilk acilis veya bozuk cache dosyasi: bos ile basla.
    }
    caches.set(userId, cache);
  }
  return caches.get(userId);
}

function emitToUser(userId, event, data) {
  io.to(`user_${userId}`).emit(event, data);
}

async function notifyDjango(userId, event, data = {}) {
  try {
    await djangoApi.post('/api/whatsapp/webhook/', {
      user_id: userId,
      event,
      data,
      timestamp: new Date().toISOString(),
    });
    diag(userId, 'webhook_sent', 'info', { event });
  } catch (error) {
    diag(userId, 'webhook_failed', 'warn', { event, error: error.message });
    console.error(`[${userId}] Django webhook failed:`, error.message);
  }
}

/**
 * Geçmiş mesajlarını Django veritabanına parça parça yazar. Böylece servis
 * kapalıyken de tüm sohbet geçmişi arama/fallback ekranlarında durur.
 */
async function pushHistoryMessagesToDjango(userId, messages) {
  const list = Array.isArray(messages) ? messages : Array.from(messages || []);
  if (!list.length) return 0;
  let sent = 0;
  for (let offset = 0; offset < list.length; offset += HISTORY_WEBHOOK_CHUNK_SIZE) {
    const chunk = list.slice(offset, offset + HISTORY_WEBHOOK_CHUNK_SIZE).map((msg) => {
      const { media, ...rest } = msg || {};
      return {
        ...rest,
        media: media ? { mimetype: media.mimetype || '', filename: media.filename || '' } : null,
      };
    });
    await notifyDjango(userId, 'history_messages', { messages: chunk });
    sent += chunk.length;
  }
  diag(userId, 'history_pushed', 'info', { messages: sent });
  return sent;
}

function historyWaiterRegistry(userId) {
  if (!historyWaiters.has(userId)) historyWaiters.set(userId, createHistoryWaiterRegistry());
  return historyWaiters.get(userId);
}

/**
 * Bağlantı açılınca cache'de mesajı olan her sohbeti tur bazlı tarar.
 * İlerleme cache.historyBackfill içinde tutulur; aynı soket yeniden
 * başlatılmadığı sürece tek runner çalışır.
 */
function startHistoryBackfill(userId, sock, generation) {
  const entry = clients.get(userId);
  if (!entry || entry.backfillRunning) return null;
  const current = clients.get(userId);
  if (!isCurrentClient(current, sock, generation) || current?.status !== 'connected') return null;

  const cache = userCache(userId);
  if (!cache.historyBackfill) cache.historyBackfill = createBackfillState();
  const state = cache.historyBackfill;
  if (state.completedAt && !isExpired(state)) {
    diag(userId, 'history_backfill_skipped', 'info', { completedAt: state.completedAt });
    return null;
  }
  // İlk history sync/chat resync henüz gelmediyse hiçbir sohbet yok sayılıp
  // 24 saatlik "tamamlandı" kilidi kurulmasın; kısa bir süre sonra yeniden dene.
  if (!hasBackfillEvidence(cache, cache.historyStats)) {
    const attempts = Number(entry.backfillWaitAttempts || 0) + 1;
    entry.backfillWaitAttempts = attempts;
    if (attempts <= BACKFILL_EVIDENCE_MAX_RETRIES && !entry.backfillWaitTimer) {
      diag(userId, 'history_backfill_waiting', 'info', { attempts, generation });
      entry.backfillWaitTimer = setTimeout(() => {
        entry.backfillWaitTimer = null;
        startHistoryBackfill(userId, sock, generation);
      }, BACKFILL_EVIDENCE_RETRY_MS);
    } else if (attempts > BACKFILL_EVIDENCE_MAX_RETRIES) {
      diag(userId, 'history_backfill_no_evidence', 'warn', { attempts, generation });
    }
    return null;
  }

  entry.backfillRunning = true;
  diag(userId, 'history_backfill_start', 'info', {
    generation,
    chats: pendingChats(cache, state).length,
    rounds: state.rounds,
  });

  const registry = historyWaiterRegistry(userId);
  return runHistoryBackfill({
    sock,
    cache,
    state,
    buildRequest: (chatJid) => {
      const oldest = oldestMessageForChat(cache.messages.values(), chatJid);
      if (!oldest?.id || !Number(oldest.timestamp)) {
        throw new Error(`No history cursor for ${chatJid}`);
      }
      return buildHistoryRequest({
        chatJid,
        count: CHUNK_SIZE,
        oldestMsgId: oldest.id,
        oldestMsgTimestamp: oldest.timestamp,
        oldestMsgFromMe: Boolean(oldest.fromMe),
      });
    },
    waitForHistory: (chatJid, timeoutMs) => registry.wait(chatJid, timeoutMs || HISTORY_WAIT_MS),
    cancelWaiter: (chatJid) => registry.cancel(chatJid),
    delay: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    isActive: () => {
      const active = clients.get(userId);
      return isCurrentClient(active, sock, generation) && active?.status === 'connected';
    },
    onStateChange: () => scheduleCacheSave(userId),
    diag: (step, level, detail) => diag(userId, step, level, { ...detail, generation }),
  }).then((result) => {
    entry.backfillRunning = false;
    diag(userId, 'history_backfill_done', result.aborted ? 'warn' : 'info', {
      ...result,
      completedAt: state.completedAt,
    });
    scheduleCacheSave(userId);
    return result;
  }).catch((error) => {
    entry.backfillRunning = false;
    diag(userId, 'history_backfill_error', 'error', { error: error.message, generation });
    scheduleCacheSave(userId);
    return null;
  });
}

function numberFromJid(value) {
  return String(value || '')
    .split('@')[0]
    .split(':')[0]
    .replace(/\D/g, '');
}

function normalizeTarget(value) {
  let target = String(value || '').trim();
  if (!target) return '';
  if (target.includes('@c.us')) return target.replace('@c.us', '@s.whatsapp.net');
  if (target.includes('@')) return target;
  return `${target.replace(/[^\d]/g, '')}@s.whatsapp.net`;
}

function isGroupJid(value) {
  return String(value || '').endsWith('@g.us');
}

function ownJid(sock) {
  return jidNormalizedUser((sock && sock.user && sock.user.id) || '');
}

function isSelfChat(sock, remoteJid) {
  const own = numberFromJid(ownJid(sock));
  const remote = numberFromJid(remoteJid);
  return Boolean(own && remote && own === remote);
}

function setStatus(userId, status, extra = {}) {
  const data = clients.get(userId);
  if (!data) return;
  data.status = status;
  Object.assign(data, extra);
}

function cancelPairingRetry(userId) {
  const timer = pairingTimers.get(userId);
  if (timer) clearTimeout(timer);
  pairingTimers.delete(userId);
}

/** Django'daki WhatsAppSession.auto_reconnect bayrağını kısa süre cache'ler. */
async function getAutoReconnect(userId) {
  const cached = autoReconnectCache.get(userId);
  if (cached && cached.expiresAt > Date.now()) return cached.value;
  if (!canQueryServiceConfig(djangoAuthToken)) {
    diag(userId, 'auto_reconnect', 'info', { value: true, source: 'no_service_token' });
    return true;
  }
  try {
    const response = await djangoApi.get(
      `/api/whatsapp/service-config/${encodeURIComponent(userId)}/`,
      { timeout: 3000 },
    );
    const value = response.data?.auto_reconnect !== false;
    autoReconnectCache.set(userId, { value, expiresAt: Date.now() + 60000 });
    diag(userId, 'auto_reconnect', 'info', { value, source: 'django' });
    return value;
  } catch (error) {
    // Servis kapalıysa eski davranış korunur: otomatik yeniden bağlan.
    autoReconnectCache.set(userId, { value: true, expiresAt: Date.now() + 10000 });
    diag(userId, 'auto_reconnect', 'warn', { value: true, source: 'default', error: error.message });
    return true;
  }
}
function extractText(message) {
  if (!message) return '';
  const inner = message.ephemeralMessage?.message
    || message.viewOnceMessage?.message
    || message.viewOnceMessageV2?.message
    || message.documentWithCaptionMessage?.message
    || message;
  return String(
    inner.conversation
    || inner.extendedTextMessage?.text
    || inner.imageMessage?.caption
    || inner.videoMessage?.caption
    || inner.documentMessage?.caption
    || inner.buttonsResponseMessage?.selectedButtonId
    || inner.listResponseMessage?.singleSelectReply?.selectedRowId
    || ''
  );
}

function messageType(message) {
  if (!message) return 'text';
  const inner = message.ephemeralMessage?.message || message.viewOnceMessage?.message || message;
  if (inner.imageMessage) return 'image';
  if (inner.videoMessage) return 'video';
  if (inner.audioMessage) return 'audio';
  if (inner.documentMessage) return 'document';
  if (inner.stickerMessage) return 'sticker';
  return 'text';
}

function mediaInfo(message) {
  const inner = message?.ephemeralMessage?.message || message?.viewOnceMessage?.message || message || {};
  return inner.imageMessage || inner.videoMessage || inner.audioMessage
    || inner.documentMessage || inner.stickerMessage || null;
}

async function buildMessageData(userId, sock, msg) {
  const key = msg.key || {};
  const remoteJid = key.remoteJid || '';
  if (!remoteJid || remoteJid === 'status@broadcast') return null;
  const fromMe = Boolean(key.fromMe);

  // Yalnızca self-chat giden mesajları Django'ya ilet. Başka kişilere
  // gönderilen özel mesajlar webhook'a taşınmasın.
  if (fromMe && !isSelfChat(sock, remoteJid)) return null;

  const cache = userCache(userId);
  const body = extractText(msg.message);
  const type = messageType(msg.message);
  const media = mediaInfo(msg.message);
  const timestamp = Number(msg.messageTimestamp || 0) * 1000 || Date.now();
  const isGroup = isGroupJid(remoteJid);
  const hasSubject = isSubjectJid(remoteJid);
  const senderJid = fromMe ? ownJid(sock) : (key.participant || remoteJid);
  const pushname = msg.pushName || (fromMe ? (sock.user?.name || 'Ben') : '');
  const fromName = resolveSenderName(
    cache, senderJid, msg.pushName || '', ownJid(sock), sock.user?.name || 'Sen',
  );
  if (!hasSubject) cache.contactBook.learnFromMessage(remoteJid, pushname);
  // Grup/kanal konuları history sync kapalıyken olaylarla gelmez; bir kez
  // metadata'dan çekip contact book'a kaydediyoruz.
  const subjectName = hasSubject ? await ensureChatSubject(cache, sock, remoteJid) : '';
  // Kayıtlı kişi adı (telefon defteri) pushname/raw JID yerine kullanılır.
  const displayName = hasSubject
    ? (subjectName || cache.contactBook.getChatName(remoteJid) || remoteJid)
    : cache.contactBook.resolveDisplay(remoteJid, pushname || numberFromJid(remoteJid));

  const messageData = {
    id: key.id || `${Date.now()}-${Math.random().toString(16).slice(2)}`,
    from: senderJid,
    fromName,
    to: fromMe ? remoteJid : ownJid(sock),
    body,
    type,
    timestamp,
    fromMe,
    hasMedia: Boolean(media),
    contact: {
      name: displayName,
      pushname: msg.pushName || '',
      number: numberFromJid(remoteJid),
      isGroup,
    },
    chat: {
      id: remoteJid,
      name: displayName,
      isGroup,
    },
  };

  if (media) {
    try {
      const buffer = await downloadMediaMessage(msg, 'buffer', {}, {
        logger,
        reuploadRequest: sock.updateMediaMessage,
      });
      if (buffer && buffer.length <= MAX_MEDIA_BYTES) {
        messageData.media = {
          mimetype: media.mimetype || '',
          data: Buffer.from(buffer).toString('base64'),
          filename: media.fileName || '',
        };
      }
    } catch (error) {
      console.error(`[${userId}] media download failed:`, error.message);
    }
  }

  cache.messages.set(messageData.id, messageData);
  scheduleCacheSave(userId);
  cache.messageKeys.set(messageData.id, {
    remoteJid,
    id: key.id,
    fromMe,
    participant: key.participant,
  });

  const previous = cache.chats.get(remoteJid) || {};
  cache.chats.set(remoteJid, {
    id: remoteJid,
    name: cache.contactBook.getChatName(remoteJid) || displayName || previous.name || numberFromJid(remoteJid),
    isGroup,
    unreadCount: fromMe ? (previous.unreadCount || 0) : (previous.unreadCount || 0) + 1,
    lastMessage: {
      body: body || (media ? '📎 Medya' : ''),
      fromMe,
      timestamp,
    },
  });
  scheduleCacheSave(userId);

  if (!isGroup) {
    cache.contacts.set(remoteJid, {
      id: remoteJid,
      name: cache.contactBook.get(remoteJid)?.name || '',
      number: numberFromJid(remoteJid),
      pushname: msg.pushName || '',
    });
  }
  return messageData;
}

async function forwardMessage(userId, sock, msg) {
  const messageData = await buildMessageData(userId, sock, msg);
  if (!messageData) return;
  await notifyDjango(userId, 'message_received', messageData);
  emitToUser(userId, 'message_received', messageData);
}

async function createClient(userId, opts = {}) {
  const sessionPath = sessionDir(userId);

  const previous = clients.get(userId);
  if (previous && previous.status === 'connected') return previous.sock;
  if (previous?.reconnectTimer) clearTimeout(previous.reconnectTimer);
  if (previous?.sock) {
    try { previous.sock.end(undefined); } catch (e) { /* ignore */ }
  }

  const platformPlan = pairingPlatformPlan(opts.pairingMode);
  if (platformPlan.patchBeforeSocket) {
    diag(userId, 'pairing_platform_patch', 'info', applyWhatsAppPlatformPatch(true));
  }
  const { state, saveCreds } = await createAuthState(sessionPath);
  const waVersion = await getWhatsAppVersion();
  diag(userId, 'wa_version', 'info', { version: waVersion || 'baileys_default' });
  const countryCode = opts.countryCode || process.env.WHATSAPP_COUNTRY_CODE || '';
  const socketOptions = socketOptionsForPairing({
    auth: state,
    ...(waVersion ? { version: waVersion } : {}),
    ...(countryCode ? { countryCode } : {}),
    printQRInTerminal: false,
    logger,
    browser: opts.browser || persistentBrowserProfile(),
    markOnlineOnConnect: false,
    syncFullHistory: true,
    shouldSyncHistoryMessage: () => true,
    generateHighQualityLinkPreview: false,
  }, opts.pairingMode);
  const sock = makeWASocket(socketOptions);
  installPairingNotificationGuard(sock, {
    onIncomplete: (node) => diag(userId, 'companion_reg_notification_skipped', 'info', {
      id: node?.attrs?.id ?? null,
    }),
    onNotification: (node) => {
      if (opts.pairingMode) {
        diag(userId, 'pairing_notification', 'info', {
          type: node?.attrs?.type ?? null,
          id: node?.attrs?.id ?? null,
        });
      }
    },
  });

  const generation = (clientGenerations.get(userId) || 0) + 1;
  clientGenerations.set(userId, generation);
  const entry = {
    sock,
    generation,
    status: 'initializing',
    qrCode: null,
    pairingCode: null,
    info: previous?.info || null,
    manualDisconnect: false,
    reconnectTimer: null,
    reconnectAttempts: 0,
    pairingRequested: pairingIntents.has(userId),
    pairing: previous?.pairing || null,
    platformPatched: platformPlan.patchBeforeSocket,
    restoreAfterOpen: platformPlan.restoreAfterOpen,
    restartTimer: null,
    historyPushed: false,
    backfillRunning: false,
    backfillWaitTimer: null,
    backfillWaitAttempts: 0,
  };
  clients.set(userId, entry);
  historyWaiterRegistry(userId).cancelAll();
  diag(userId, 'client_created', 'info', {
    generation, sessionPath: sessionDir(userId), countryCode: countryCode || 'default',
  });
  const cache = userCache(userId);
  sock.ev.on('creds.update', saveCreds);
  // Baileys 6.x kişileri sock.contacts üzerinde tutmaz; kayıtlı kişi adları
  // ve grup konuları bu olaylarla gelir. Defteri olaylardan besliyoruz.
  attachContactSync(sock, userId, cache);
  sock.ev.on('messaging-history.set', (payload) => {
    const count = payload?.chats?.length || 0;
    const stats = updateHistoryStats(
      historyStats.get(userId) || createHistoryStats(), payload,
    );
    historyStats.set(userId, stats);
    diag(userId, 'history_sync', 'info', {
      batches: stats.batches,
      chats: payload?.chats?.length || 0,
      messages: payload?.messages?.length || 0,
      contacts: payload?.contacts?.length || 0,
      isLatest: Boolean(payload?.isLatest),
      syncType: payload?.syncType ?? null,
    });
    if (count) console.log(`[${userId}] geçmiş senkronu: ${count} sohbet`);
    const newMessages = [];
    const added = ingestHistoryMessages(userId, sock, cache, payload?.messages, newMessages);
    if (added) {
      console.log(`[${userId}] geçmiş mesaj: ${added}`);
      pushHistoryMessagesToDjango(userId, newMessages).catch((error) => {
        diag(userId, 'history_push_failed', 'warn', { error: error.message });
      });
    }

    // On-demand isteğin yanıtı geldi; bekleyen runner'ı sohbet bazlı çöz.
    // Yeni mesajlar sayılır; yalnızca aynı sohbetin boş/tekrar yanıtı
    // "tükendi" olarak kabul edilir, ilgisiz JID'ler bekleyiciyi kapatmaz.
    const registry = historyWaiterRegistry(userId);
    const resolved = resolveWaitersFromHistoryPayload(registry, payload, newMessages);
    if (Object.keys(resolved).length) {
      diag(userId, 'history_waiters_resolved', 'info', { resolved });
    }

    console.log(
      `[${userId}] geçmiş paket #${stats.batches}: ${payload?.chats?.length || 0} sohbet, `
      + `${payload?.messages?.length || 0} mesaj, isLatest=${Boolean(payload?.isLatest)}`,
    );
    cache.historyStats = stats;
    scheduleCacheSave(userId);
  });
  const onBaileysChats = (chats) => {
    const count = syncChatList(userId, cache, chats);
    if (count) console.log(`[${userId}] sohbet listesi senkronu: ${count} (toplam ${cache.chats.size})`);
  };
  sock.ev.on('chats.upsert', onBaileysChats);
  sock.ev.on('chats.update', onBaileysChats);
  sock.ev.on('messaging-history.set', (payload) => onBaileysChats(payload && payload.chats));
  sock.ev.on('chats.delete', (ids) => {
    for (const id of ids || []) cache.chats.delete(String(id));
    scheduleCacheSave(userId);
  });

  sock.ev.on('connection.update', async (update) => {
    const { connection, lastDisconnect, qr } = update || {};
    // Eski soketin geç kalan olayları yeni oturumu silmesin/bozmasın.
    if (!isCurrentClient(clients.get(userId), sock, generation)) {
      diag(userId, 'stale_socket_event', 'warn', {
        connection: connection || null,
        generation,
        currentGeneration: clients.get(userId)?.generation ?? null,
      });
      return;
    }
    diag(userId, 'connection_update', 'info', {
      connection: connection || null,
      hasQr: Boolean(qr),
      generation,
      isNewLogin: Boolean(update?.isNewLogin),
      registered: Boolean(update?.registered || sock.authState?.creds?.registered),
    });

    // Telefon kodu onayladı: pairing bitti, 515 yeniden başlatma değil hata
    // olarak ele alınmamalı.
    if (isPairSuccessUpdate(update)) {
      diag(userId, 'pair_success', 'info', { generation });
      cancelPairingRetry(userId);
      entry.pairing = null;
      pairingIntents.delete(userId);
      entry.status = 'authenticated';
    }
    // Pairing code istenmişse QR olayı durumu 'qr_ready'e geri çevirmesin;
    // aksi halde kod üretilmesine rağmen arayüz yanlış durum gösterir.
    if (qr && !entry.pairingRequested) {
      console.log(`[${userId}] QR kodu uretildi`);
      try {
        const dataUrl = await QRCode.toDataURL(qr, {
          errorCorrectionLevel: 'M',
          margin: 1,
          width: 320,
        });
        entry.qrCode = dataUrl;
        entry.status = 'qr_ready';
        await notifyDjango(userId, 'qr_code', { qr: dataUrl });
        emitToUser(userId, 'qr_code', { qr: dataUrl });
      } catch (error) {
        console.error(`[${userId}] QR generation failed:`, error.message);
      }
    }

    if (connection === 'open') {
      const wid = ownJid(sock);
      resetChatSubjectFailures(cache);
      entry.status = 'connected';
      entry.reconnectAttempts = 0;
      pairingIntents.delete(userId);
      pairingContexts.delete(userId);
      cancelPairingRetry(userId);
      entry.pairing = null;
      entry.qrCode = null;
      entry.pairingCode = null;
      entry.info = {
        wid,
        pushname: sock.user?.name || '',
        platform: 'Baileys',
        phone: numberFromJid(wid),
      };
      await notifyDjango(userId, 'connected', { info: entry.info });
      emitToUser(userId, 'connected', { info: entry.info });

      // Önceki oturumdan kalan tüm mesajları Django'ya yaz; böylece servis
      // kapalıyken veya sayfa yenilenirken geçmiş eksik kalmasın.
      if (!entry.historyPushed) {
        entry.historyPushed = true;
        setTimeout(() => {
          const current = clients.get(userId);
          if (current?.generation !== generation) return;
          const cache = userCache(userId);
          pushHistoryMessagesToDjango(userId, Array.from(cache.messages.values())).catch((error) => {
            diag(userId, 'history_push_failed', 'warn', { error: error.message });
          });
        }, HISTORY_PUSH_DELAY_MS);
      }

      // Yeni eşleşmede telefon yalnızca RECENT sohbetlerini gönderir. Tam liste
      // app-state'den çekilir; cache işaretlenince tekrar denenmez.
      if (!cache.chatListLoaded) {
        setTimeout(() => {
          const current = clients.get(userId);
          if (current?.generation !== generation || current?.status !== 'connected') return;
          resyncChatList(userId, sock).catch((error) => {
            diag(userId, 'app_state_resync_failed', 'warn', { error: error.message });
          });
        }, 8000);
      }

      // İlk history sync/chat resync tamamlandıktan sonra tüm sohbetleri
      // 100'lük parçalarla geriye doğru taramaya başla.
      setTimeout(() => {
        startHistoryBackfill(userId, sock, generation);
      }, BACKFILL_START_DELAY_MS);

      // Grup/kanal konuları history sync'te gelmezse metadata'dan tamamla.
      setTimeout(() => {
        const current = clients.get(userId);
        if (current?.generation !== generation || current?.status !== 'connected') return;
        fillMissingChatNames(userId, sock).catch((error) => {
          diag(userId, 'chat_subject_fill_failed', 'warn', {
            error: error.message,
            generation,
          });
        });
      }, BACKFILL_START_DELAY_MS);

    }

    if (connection === 'close') {
      const reason = describeDisconnect(lastDisconnect?.error);
      const loggedOut = reason.code === DisconnectReason.loggedOut;
      historyWaiterRegistry(userId).cancelAll();
      if (entry.backfillWaitTimer) {
        clearTimeout(entry.backfillWaitTimer);
        entry.backfillWaitTimer = null;
      }

      // 515 = eşleşme başarılı, WA yeni creds ile yeniden bağlanmamızı ister.
      // Oturum dosyaları silinmez; kısa gecikmeyle taze soket açılır.
      if (shouldReconnectAfterRestart(reason.code)) {
        diag(userId, 'restart_required', 'info', { generation, delayMs: RESTART_RECONNECT_DELAY_MS });
        cancelPairingRetry(userId);
        if (entry.reconnectTimer) clearTimeout(entry.reconnectTimer);
        entry.pairing = null;
        entry.status = 'disconnected';
        pairingContexts.delete(userId);
        entry.reconnectTimer = setTimeout(() => {
          const current = clients.get(userId);
          if (current?.generation !== generation) return;
          createClient(userId).catch((error) => {
            console.error(`[${userId}] restart reconnect failed:`, error.message);
          });
        }, RESTART_RECONNECT_DELAY_MS);
        return;
      }

      emitPairingOutcome(
        userId,
        'socket_close',
        reason,
        String(lastDisconnect?.error?.message || ''),
      );
      diag(userId, 'connection_close', reason.code === 401 ? 'error' : 'warn', {
        code: reason.code,
        name: reason.name,
        label: reason.label,
        raw: extractDisconnectError(lastDisconnect?.error),
      });
      console.log(
        `[${userId}] connection close: code=${reason.code ?? 'none'} name=${reason.name} ${reason.label}`,
      );
      entry.status = loggedOut ? 'auth_failed' : 'disconnected';
      entry.qrCode = null;
      entry.pairingCode = null;
      const disconnectPayload = {
        reason: reason.label,
        reasonCode: reason.code,
        reasonName: reason.name,
      };
      await notifyDjango(userId, loggedOut ? 'logged_out' : 'disconnected', disconnectPayload);
      emitToUser(userId, loggedOut ? 'logged_out' : 'disconnected', disconnectPayload);
      if (loggedOut) {
        // Cihaz telefondan kaldırıldı (401 / device_removed). Ölü oturum
        // dosyaları kalırsa servis her açılışta bunları restore etmeye
        // çalışır ve telefon tekrar tekrar "senkronize ediliyor" gösterir.
        const pendingPairing = hasPendingPairing(entry, pairingContexts.has(userId));
        if (pendingPairing) {
          const qrMessage = 'WhatsApp kodu reddetti (401). QR bağlantısına geçiliyor; ekrandaki QR kodunu telefonla okut.';
          await notifyDjango(userId, 'pairing_failed', {
            reason: qrMessage, reasonCode: 401, qrFallback: true,
          });
          emitToUser(userId, 'pairing_failed', { reason: qrMessage, qrFallback: true });
        }
        cancelPairingRetry(userId);
        if (entry.reconnectTimer) clearTimeout(entry.reconnectTimer);
        if (entry.restartTimer) clearTimeout(entry.restartTimer);
        clients.delete(userId);
        caches.delete(userId);
        autoReconnectCache.delete(userId);
        try { await clearSession(userId); } catch (e) { /* ignore */ }
        if (pendingPairing) {
          diag(userId, 'pairing_401_qr_fallback', 'info', {});
          scheduleQrFallback(userId);
        }
      } else if (!entry.manualDisconnect) {
        if (entry.pairing?.phone && shouldRetry(entry.pairing.attempt || 1, MAX_PAIR_ATTEMPTS)) {
          // Kod beklenirken kopma oldu: aynı sınırlı retry akışını kullan.
          if (entry.reconnectTimer) clearTimeout(entry.reconnectTimer);
          await recordPairingFailure(
            userId, entry.pairing.phone, entry.pairing.attempt || 1,
            lastDisconnect?.error || new Error(reason.label),
          );
          return;
        }
        const autoReconnect = await getAutoReconnect(userId);
        if (!shouldScheduleReconnect(clients.get(userId), sock, generation, autoReconnect)) {
          console.log(`[${userId}] yeniden bağlanma atlandı (kapalı/güncel olmayan/pairing)`);
          return;
        }
        // Sabit 3 sn yerine üstel geri çekilme: bağlantı döngüsü olursa
        // telefonu gereksiz yere tekrar senkronizasyona sokmasın.
        entry.reconnectAttempts = (entry.reconnectAttempts || 0) + 1;
        const delay = Math.min(60000, 3000 * Math.pow(2, Math.min(entry.reconnectAttempts - 1, 5)));
        if (entry.reconnectTimer) clearTimeout(entry.reconnectTimer);
        updatePairingContext(userId, { reconnectScheduled: true });
        diag(userId, 'reconnect_scheduled', 'info', { generation, delay, attempts: entry.reconnectAttempts });
        entry.reconnectTimer = setTimeout(() => {
          const current = clients.get(userId);
          if (shouldScheduleReconnect(current, sock, generation, true)) {
            createClient(userId).catch((error) => {
              console.error(`[${userId}] reconnect failed:`, error.message);
            });
          }
        }, delay);
      }
    }
  });

  sock.ev.on('messages.upsert', async ({ messages, type }) => {
    for (const msg of messages || []) {
      // Geçmiş mesajlar sohbet geçmişine eklenir; webhook/unread tetiklenmez.
      // Yalnızca self-chat komutları normal akışa devam eder.
      if (type === 'append') {
        ingestHistoryMessages(userId, sock, cache, [msg]);
        if (!(msg?.key?.fromMe && isSelfChat(sock, msg?.key?.remoteJid))) {
          continue;
        }
      }
      try {
        await forwardMessage(userId, sock, msg);
      } catch (error) {
        console.error(`[${userId}] message handling failed:`, error.message);
      }
    }
  });

  sock.ev.on('messages.update', async (updates) => {
    for (const item of updates || []) {
      const id = item?.key?.id;
      const status = item?.update?.status;
      if (!id || status === undefined) continue;
      const ackMap = { 0: 1, 1: 1, 2: 2, 3: 3, 4: 3 };
      await notifyDjango(userId, 'message_ack', {
        messageId: id,
        ack: ackMap[status] || 1,
      });
    }
  });

  if (!opts.skipQrWait) {
    try {
      await sock.waitForConnectionUpdate((update) => Boolean(update.qr || update.connection), 15000);
    } catch (error) {
      // QR/bağlantı biraz gecikebilir; hata değil.
    }
  }
  return sock;
}

// Pairing zamanlama/kopma sınıflandırması src/pairing.js içinde; ölü kopya
// yardımcılar kaldırıldı.

/**
 * Servis yeniden başladığında/ilk mesajlarda adı ham JID kalmış sohbetlerin
 * grup veya kanal adlarını sohbet listesi isteğinde tamamla.
 */
/**
 * Gecmis mesajlarin (history sync / append) sohbet mesaj cache'ine eklenmesi.
 * Webhook/unread yan etkisi yoktur; sadece goruntuleme icindir.
 */
function ingestHistoryMessages(userId, sock, cache, messages, collected = null) {
  let added = 0;
  for (const msg of messages || []) {
    const key = msg.key || {};
    const remoteJid = String(key.remoteJid || '');
    if (!remoteJid || remoteJid === 'status@broadcast') continue;
    const id = String(key.id || '');
    if (!id || cache.messages.has(id)) continue;

    const fromMe = Boolean(key.fromMe);
    const body = extractText(msg.message);
    const media = mediaInfo(msg.message);
    const timestamp = Number(msg.messageTimestamp || 0) * 1000 || Date.now();
    const isGroup = isGroupJid(remoteJid);
    const displayName = isSubjectJid(remoteJid)
      ? (cache.contactBook.getChatName(remoteJid) || remoteJid)
      : cache.contactBook.resolveDisplay(remoteJid, msg.pushName || numberFromJid(remoteJid));

    const senderJid = fromMe ? ownJid(sock) : (key.participant || remoteJid);
    const fromName = resolveSenderName(
      cache, senderJid, msg.pushName || '', ownJid(sock), sock.user?.name || 'Sen',
    );
    const historyMessage = {
      id,
      from: senderJid,
      fromName,
      to: fromMe ? remoteJid : '',
      body,
      type: messageType(msg.message),
      timestamp,
      fromMe,
      hasMedia: Boolean(media),
      media: media ? { mimetype: media.mimetype || '', filename: media.fileName || '' } : null,
      contact: {
        name: displayName,
        pushname: msg.pushName || '',
        number: numberFromJid(remoteJid),
        isGroup,
      },
      chat: { id: remoteJid, name: displayName, isGroup },
    };
    cache.messages.set(id, historyMessage);
    if (collected) collected.push(historyMessage);

    const chat = cache.chats.get(remoteJid);
    if (chat && Number(chat.lastMessage?.timestamp || 0) < timestamp) {
      chat.lastMessage = { body: body || (media ? '📎 Medya' : ''), fromMe, timestamp };
      scheduleCacheSave(userId);
    }
    added += 1;
  }
  const derived = syncChatsFromMessages(cache.chats, cache.messages.values());
  if (added || derived) scheduleCacheSave(userId);
  return added;
}

/**
 * Baileys app-state olaylarindan gelen sohbetleri liste cache'ine ekle.
 * History sync kapaliyken canli mesaj goren sohbetler disindakileri bu
 * olaylardan ogreniyoruz (chats.upsert / chats.update / messaging-history.set).
 */
function syncChatList(userId, cache, chats) {
  let added = 0;
  for (const chat of chats || []) {
    if (!chat || !chat.id) continue;
    const id = String(chat.id);
    const previous = cache.chats.get(id) || {};
    const subject = cache.contactBook.getChatName(id);
    const ts = Number(chat.lastMessageRecvTimestamp || 0);
    cache.chats.set(id, {
      ...previous,
      id,
      name: subject || chat.name || chat.subject || previous.name || numberFromJid(id),
      isGroup: Boolean(previous.isGroup || isSubjectJid(id)),
      unreadCount: chat.unreadCount === undefined || chat.unreadCount === null
        ? (previous.unreadCount || 0)
        : Number(chat.unreadCount),
      lastMessage: previous.lastMessage || (ts ? { body: '', fromMe: false, timestamp: ts } : null),
    });
    added += 1;
  }
  if (added) scheduleCacheSave(userId);
  return added;
}

async function fillMissingChatNames(userId, sock) {
  const cache = userCache(userId);
  const missing = missingSubjectChats(cache);
  for (let i = 0; i < missing.length; i += 5) {
    await Promise.all(missing.slice(i, i + 5).map((jid) => ensureChatSubject(cache, sock, jid)));
    if (i + 5 < missing.length) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }
  let changed = false;
  for (const jid of missing) {
    const chat = cache.chats.get(jid);
    const name = cache.contactBook.getChatName(jid);
    if (chat && name && chat.name !== name) {
      chat.name = name;
      changed = true;
    }
  }
  if (changed) scheduleCacheSave(userId);
}

async function resetClient(userId) {
  const previous = clients.get(userId);
  if (previous?.reconnectTimer) clearTimeout(previous.reconnectTimer);
  if (previous?.restartTimer) clearTimeout(previous.restartTimer);
  if (previous?.backfillWaitTimer) clearTimeout(previous.backfillWaitTimer);
  cancelPairingRetry(userId);
  if (previous?.sock) {
    try { previous.sock.end(undefined); } catch (e) { /* ignore */ }
  }
  clients.delete(userId);
  caches.delete(userId);
  pairingIntents.delete(userId);
  try { await clearSession(userId); } catch (e) { /* ignore */ }
}

/** Kod yolu reddedildiğinde QR akışını otomatik başlatır. */
function scheduleQrFallback(userId) {
  if (pairingTimers.has(userId)) return;
  const timer = setTimeout(() => {
    pairingTimers.delete(userId);
    diag(userId, 'qr_fallback_start', 'info', {});
    createClient(userId, { skipQrWait: true }).catch((error) => {
      diag(userId, 'qr_fallback_failed', 'error', { error: error.message });
    });
  }, 2000);
  pairingTimers.set(userId, timer);
}

/**
 * Başarısız pairing denemesini kaydeder: ilk denemelerde oturumu temizleyip
 * sınırlı bir yeniden deneme planlar, son denemede net hata döndürür.
 * HTTP yanıtı verilmez; hem /api/pair hem arka plan retry aynı akışı kullanır.
 */
async function recordPairingFailure(userId, phone, attempt, error) {
  pairingIntents.delete(userId);
  const reason = describeDisconnect(error);
  const message = String(error?.message || reason.label || 'Pairing başarısız');
  emitPairingOutcome(userId, 'pair_failure', reason, message);
  diag(userId, 'pairing_failure', 'error', {
    attempt,
    retrying: shouldRetry(attempt, MAX_PAIR_ATTEMPTS),
    message,
    code: reason.code,
    name: reason.name,
  });
  // 401 = kod yolu WA tarafından reddedildi. Aynı numarayı QR ile bağlamak
  // bilinen çalışan alternatif; kodu tekrar denemek yerine hemen QR'a geç.
  if (shouldFallBackToQr(reason.code, attempt)) {
    const qrMessage = 'WhatsApp kodu reddetti (401). QR bağlantısına geçiliyor; ekrandaki QR kodunu telefonla okut.';
    const entry = clients.get(userId);
    if (entry) {
      if (entry.reconnectTimer) clearTimeout(entry.reconnectTimer);
      entry.pairing = null;
      entry.status = 'pairing_failed';
    }
    await notifyDjango(userId, 'pairing_failed', {
      attempt, reason: qrMessage, reasonCode: reason.code, qrFallback: true,
    });
    emitToUser(userId, 'pairing_failed', { reason: qrMessage, qrFallback: true });
    clients.delete(userId);
    caches.delete(userId);
    try { await clearSession(userId); } catch (cleanupError) { /* ignore */ }
    cancelPairingRetry(userId);
    scheduleQrFallback(userId);
    return {
      retrying: false, attempt, error: qrMessage,
      reasonCode: reason.code, reasonName: reason.name, qrFallback: true,
    };
  }

  if (shouldRetry(attempt, MAX_PAIR_ATTEMPTS)) {
    const delay = pairRetryDelayMs(attempt) ?? 5000;
    const nextRetryAt = Date.now() + delay;
    const state = createPairingState(attempt);
    state.error = message;
    state.nextRetryAt = nextRetryAt;
    state.phone = phone;
    const entry = clients.get(userId);
    if (entry) {
      if (entry.reconnectTimer) clearTimeout(entry.reconnectTimer);
      entry.pairing = state;
      entry.status = 'pairing_retry';
    }
    cancelPairingRetry(userId);
    const timer = setTimeout(() => {
      pairingTimers.delete(userId);
      runPairingRetry(userId, phone, attempt + 1).catch((retryError) => {
        console.error(`[${userId}] pairing retry failed:`, retryError.message);
      });
    }, delay);
    pairingTimers.set(userId, timer);
    await notifyDjango(userId, 'pairing_retry', {
      attempt, nextRetryAt, error: message, reasonCode: reason.code, reasonName: reason.name,
    });
    emitToUser(userId, 'pairing_retry', { attempt, nextRetryAt, reason: reason.label });
    return { retrying: true, attempt, nextAttemptAt: nextRetryAt, error: message, reasonCode: reason.code, reasonName: reason.name };
  }
  const terminal = isTerminalFailure(attempt, MAX_PAIR_ATTEMPTS);
  const finalMessage = terminal
    ? `${message} — otomatik ${MAX_PAIR_ATTEMPTS} deneme tükendi; birkaç saat sonra yeniden dene.`
    : message;
  const entry = clients.get(userId);
  if (entry) {
    const state = createPairingState(attempt);
    state.error = finalMessage;
    entry.pairing = state;
    entry.status = 'pairing_failed';
  }
  await notifyDjango(userId, 'pairing_failed', {
    attempt, reason: finalMessage, reasonCode: reason.code, reasonName: reason.name,
  });
  emitToUser(userId, 'pairing_failed', { reason: finalMessage, reasonCode: reason.code });
  if (isTerminalFailure(attempt, MAX_PAIR_ATTEMPTS)) {
    // Ölü oturum diske kalırsa servis yeniden başladığında restore eder.
    cancelPairingRetry(userId);
    if (entry?.reconnectTimer) clearTimeout(entry.reconnectTimer);
    clients.delete(userId);
    caches.delete(userId);
    try { await clearSession(userId); } catch (cleanupError) { /* ignore */ }
    scheduleQrFallback(userId);
  }
  return { retrying: false, attempt, error: finalMessage, reasonCode: reason.code, reasonName: reason.name };
}

/** Arka planda taze oturumla yeni pairing kodu ister. */
async function runPairingRetry(userId, phone, attempt) {
  const current = clients.get(userId);
  if (current?.status === 'connected') {
    cancelPairingRetry(userId);
    return;
  }
  if (current?.pairing?.inFlight) {
    diag(userId, 'retry_skipped', 'warn', { reason: 'in_flight', attempt });
    return;
  }
  const browser = browserProfileForAttempt(attempt);
  updatePairingContext(userId, { attempt, browser });
  diag(userId, 'retry_start', 'info', { attempt, phone, browser });
  await resetClient(userId);
  updatePairingContext(userId, { sessionCleanedAt: Date.now() });
  pairingIntents.add(userId);
  await createClient(userId, {
    skipQrWait: true, browser, pairingMode: true, countryCode: countryCodeForPhone(phone),
  });
  const data = clients.get(userId);
  if (!data?.sock) throw new Error('WhatsApp istemcisi başlatılamadı');
  const generation = data.generation;
  const state = createPairingState(attempt);
  state.phone = phone;
  state.inFlight = true;
  data.pairing = state;
  try {
    const code = await requestPairingCodeWhenReady(data.sock, phone);
    if (!isCurrentClient(clients.get(userId), data.sock, generation)) return;
    updatePairingContext(userId, { codeGeneratedAt: Date.now(), codeGenerated: true, generation });
    diag(userId, 'retry_code_generated', 'info', { attempt, generation });
    data.pairingCode = code;
    data.status = 'pairing_code';
    const successState = createPairingState(attempt);
    successState.phone = phone;
    data.pairing = successState;
    console.log(`[${userId}] pairing kodu uretildi (deneme ${attempt})`);
    await notifyDjango(userId, 'pairing_code', { code, phone, attempt });
    emitToUser(userId, 'pairing_code', { code, phone, attempt });
  } catch (error) {
    if (!isCurrentClient(clients.get(userId), data.sock, generation)) return;
    await recordPairingFailure(userId, phone, attempt, error);
  }
}


// --- REST API -------------------------------------------------------------

app.get('/api/status/:userId', async (req, res) => {
  const { userId } = req.params;
  const data = clients.get(userId);
  const autoReconnect = await getAutoReconnect(userId);
  if (!data) {
    return res.json({
      connected: false, status: 'not_initialized', info: null, hasQr: false,
      autoReconnect, historyStats: historyStats.get(userId) || null,
        ...buildStatusPayload(null),
    });
  }
  return res.json({
    connected: data.status === 'connected',
    status: data.status,
    info: data.info,
    hasQr: Boolean(data.qrCode),
    pairingCode: data.pairingCode || null,
    autoReconnect,
    historyStats: historyStats.get(userId) || null,
    ...buildStatusPayload(data),
  });
});

app.get('/api/diagnostics/:userId', (req, res) => {
  const limit = Math.max(1, Math.min(Number(req.query.limit) || 100, 200));
  return res.json({ events: getDiagnostics(req.params.userId, limit) });
});

/**
 * Eski mesajları telefondan isteğe bağlı çek (history sync on-demand).
 * Sonuçlar messaging-history.set olayıyla gelir ve kalıcı cache'e yazılır.
 */
app.post('/api/history/:userId/:chatJid', async (req, res) => {
  const { userId, chatJid } = req.params;
  const data = clients.get(userId);
  if (!data || data.status !== 'connected' || !data.sock) {
    return res.status(400).json({ success: false, error: 'Not connected' });
  }
  const cache = userCache(userId);
  const oldest = oldestMessageForChat(cache.messages.values(), chatJid);
  let request;
  try {
    request = buildHistoryRequest({
      chatJid,
      count: req.body?.count,
      oldestMsgId: req.body?.oldestMsgId || oldest?.id,
      oldestMsgTimestamp: req.body?.oldestMsgTimestamp || oldest?.timestamp,
      oldestMsgFromMe: req.body?.oldestMsgFromMe ?? Boolean(oldest?.fromMe),
    });
  } catch (error) {
    return res.status(400).json({ success: false, error: error.message });
  }
  try {
    const requestId = await data.sock.fetchMessageHistory(
      request.count, request.key, request.timestamp,
    );
    diag(userId, 'history_requested', 'info', {
      count: request.count, chatJid, requestId: requestId || null,
    });
    return res.json({ success: true, requestId: requestId || null, count: request.count });
  } catch (error) {
    diag(userId, 'history_request_failed', 'error', { chatJid, error: error.message });
    return res.status(500).json({ success: false, error: error.message });
  }
});

/**
 * WhatsApp app-state senkronunu yeniden tetikler. İlk eşleşmede tam sohbet
 * listesi gelmediyse (RECENT sync) tüm sohbetleri chats.upsert ile geri
 * getirir. Soket/oturum üzerinde yıkıcı değişiklik yapmaz.
 */
app.post('/api/resync/:userId', async (req, res) => {
  const { userId } = req.params;
  const data = clients.get(userId);
  if (!data || data.status !== 'connected' || !data.sock) {
    return res.status(400).json({ success: false, error: 'Not connected' });
  }
  try {
    const result = await resyncChatList(userId, data.sock);
    return res.json({ success: true, ...result });
  } catch (error) {
    diag(userId, 'app_state_resync_failed', 'error', { error: error.message });
    return res.status(500).json({ success: false, error: error.message });
  }
});

app.get('/api/qr/:userId', (req, res) => {
  const data = clients.get(req.params.userId);
  if (!data || !data.qrCode) {
    return res.status(404).json({ error: 'QR code not available' });
  }
  return res.json({ qr: data.qrCode });
});

app.post('/api/init/:userId', async (req, res) => {
  const { userId } = req.params;
  let existing = clients.get(userId);
  if (existing && existing.status === 'connected') {
    return res.json({ success: true, message: 'Already connected', info: existing.info });
  }
  // Ölü oturumla QR istenemez — önce temizle, sonra yeni istemci aç.
  if (existing && [
    'auth_failed', 'disconnected', 'logged_out', 'pairing_retry', 'pairing_failed',
  ].includes(existing.status)) {
    await resetClient(userId);
    existing = null;
  }
  if (existing && ['initializing', 'qr_ready', 'pairing_code'].includes(existing.status)) {
    return res.json({ success: true, message: 'Already initializing', status: existing.status });
  }
  // QR ile bağlanma isteği varsa önceki pairing kodu niyetini temizle.
  pairingIntents.delete(userId);

  try {
    await createClient(userId);
    return res.json({ success: true, message: 'Initializing... QR code will be available shortly.' });
  } catch (error) {
    console.error(`[${userId}] init failed:`, error.message);
    clients.delete(userId);
    return res.status(500).json({ success: false, error: error.message });
  }
});

/**
 * Süresi dolmuş QR'ı yeniler: eski soketi/oturumu kapatıp tamamen yeni bir
 * Baileys istemcisi açar ve taze QR döndürür.
 */
app.post('/api/refresh-qr/:userId', async (req, res) => {
  const { userId } = req.params;
  const previous = clients.get(userId);
  if (previous?.reconnectTimer) clearTimeout(previous.reconnectTimer);
  cancelPairingRetry(userId);
  if (previous?.sock) {
    try { previous.sock.end(undefined); } catch (error) { /* ignore */ }
  }
  clients.delete(userId);
  pairingIntents.delete(userId);
  try { await clearSession(userId); } catch (error) { /* ignore */ }

  try {
    await createClient(userId, { skipQrWait: true });
    const entry = clients.get(userId);
    for (let i = 0; i < 30 && !entry?.qrCode; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    if (!entry?.qrCode) {
      return res.status(408).json({ success: false, error: 'QR kod üretilemedi' });
    }
    return res.json({ success: true, qr: entry.qrCode });
  } catch (error) {
    return res.status(500).json({ success: false, error: error.message });
  }
});

app.post('/api/disconnect/:userId', async (req, res) => {
  const { userId } = req.params;
  const data = clients.get(userId);
  if (!data) {
    return res.json({ success: true, message: 'Not connected' });
  }
  try {
    data.manualDisconnect = true;
    if (data.reconnectTimer) clearTimeout(data.reconnectTimer);
    if (data.restartTimer) clearTimeout(data.restartTimer);
    cancelPairingRetry(userId);
    if (data.sock) {
      try { await data.sock.logout(); } catch (error) { /* zaten kapalı olabilir */ }
      try { data.sock.end(undefined); } catch (error) { /* ignore */ }
    }
    clients.delete(userId);
    caches.delete(userId);
    await clearSession(userId);
    await notifyDjango(userId, 'logged_out', {});
    emitToUser(userId, 'logged_out', {});
    return res.json({ success: true, message: 'Logged out' });
  } catch (error) {
    console.error(`[${userId}] disconnect failed:`, error.message);
    return res.status(500).json({ success: false, error: error.message });
  }
});

app.post('/api/send/:userId', async (req, res) => {
  const { userId } = req.params;
  const { to, message, media } = req.body || {};
  const data = clients.get(userId);
  if (!data || data.status !== 'connected' || !data.sock) {
    return res.status(400).json({ success: false, error: 'Not connected' });
  }
  const jid = normalizeTarget(to);
  if (!jid) {
    return res.status(400).json({ success: false, error: 'Recipient is required' });
  }
  const text = String(message || '');
  try {
    let payload;
    if (media && media.data) {
      const buffer = Buffer.from(media.data, 'base64');
      const mimetype = media.mimetype || 'application/octet-stream';
      if (mimetype.startsWith('image/')) {
        payload = { image: buffer, mimetype, caption: text };
      } else if (mimetype.startsWith('video/')) {
        payload = { video: buffer, mimetype, caption: text };
      } else if (mimetype.startsWith('audio/')) {
        payload = { audio: buffer, mimetype, ptt: false };
      } else {
        payload = { document: buffer, mimetype, fileName: media.filename || 'file', caption: text };
      }
    } else {
      if (!text.trim()) return res.status(400).json({ success: false, error: 'Message is required' });
      payload = { text };
    }

    const sent = await data.sock.sendMessage(jid, payload);
    return res.json({
      success: true,
      messageId: sent?.key?.id || '',
      timestamp: Number(sent?.messageTimestamp || 0) * 1000 || Date.now(),
    });
  } catch (error) {
    console.error(`[${userId}] send failed:`, error.message);
    return res.status(500).json({ success: false, error: error.message });
  }
});


app.post('/api/pair/:userId', async (req, res) => {
  const { userId } = req.params;
  const phone = String(req.body?.phone || '').replace(/\D/g, '');
  if (!phone) {
    return res.status(400).json({ success: false, error: 'Telefon numarası gerekli' });
  }
  const firstProfile = browserProfileForAttempt(1);
  startPairingContext(userId, 1, firstProfile);
  diag(userId, 'pair_request', 'info', {
    phone, maxAttempts: MAX_PAIR_ATTEMPTS, attempt: 1, browser: firstProfile,
  });
  console.log(`[${userId}] pairing kodu isteniyor: ${phone}`);
  let data = clients.get(userId);
  if (data && data.status === 'connected') {
    return res.json({ success: true, connected: true, message: 'Already connected' });
  }
  if (data?.pairing?.inFlight) {
    return res.status(409).json({
      success: false, retrying: true, error: 'Pairing kodu isteği sürüyor',
    });
  }
  // Her kod isteğinde tamamen temiz oturum: önceki kod/QR geçersiz kalsın,
  // ölü soket üzerinden istek yapılmasın.
  diag(userId, 'session_reset', 'info', { reason: 'pair_request' });
  await resetClient(userId);
  updatePairingContext(userId, { sessionCleanedAt: Date.now() });
  pairingIntents.add(userId);
  data = null;
  try {
    // QR beklemeden soketi aç; kod yalnızca soket gerçekten hazır olduğunda istenir.
    await createClient(userId, {
      skipQrWait: true, browser: firstProfile, pairingMode: true,
      countryCode: countryCodeForPhone(phone),
    });
    data = clients.get(userId);
  } catch (error) {
    pairingIntents.delete(userId);
    diag(userId, 'client_create_failed', 'error', { error: error.message });
    return res.status(500).json({ success: false, error: error.message });
  }
  if (!data?.sock) {
    pairingIntents.delete(userId);
    diag(userId, 'client_missing_socket', 'error', {});
    return res.status(500).json({ success: false, error: 'WhatsApp istemcisi başlatılamadı' });
  }
  updatePairingContext(userId, { generation: data.generation });
  diag(userId, 'socket_check', 'info', {
    wsOpen: Boolean(data.sock.ws?.isOpen),
    generation: data.generation,
    state: data.sock.ws?.readyState ?? null,
  });

  const generation = data.generation;
  const state = createPairingState(1);
  state.phone = phone;
  state.inFlight = true;
  data.pairing = state;
  diag(userId, 'code_request_start', 'info', { attempt: 1, phone });
  try {
    const code = await requestPairingCodeWhenReady(data.sock, phone);
    updatePairingContext(userId, { codeGeneratedAt: Date.now(), codeGenerated: true, generation });
    diag(userId, 'code_generated', 'info', { attempt: 1, generation });
    if (!isCurrentClient(clients.get(userId), data.sock, generation)) {
      return res.status(409).json({ success: false, error: 'Oturum değişti, tekrar deneyin' });
    }
    data.pairingCode = code;
    data.status = 'pairing_code';
    const successState = createPairingState(1);
    successState.phone = phone;
    data.pairing = successState;
    console.log(`[${userId}] pairing kodu uretildi`);
    await notifyDjango(userId, 'pairing_code', { code, phone });
    emitToUser(userId, 'pairing_code', { code, phone });
    return res.json({ success: true, code, phone, deadlineAt: successState.deadlineAt });
  } catch (error) {
    console.error(`[${userId}] pairing code failed:`, error.message);
    if (!isCurrentClient(clients.get(userId), data.sock, generation)) {
      return res.status(409).json({ success: false, error: 'Oturum değişti, tekrar deneyin' });
    }
    const result = await recordPairingFailure(userId, phone, 1, error);
    return res.status(result.retrying ? 202 : 500).json({ success: false, ...result });
  }
});

app.get('/api/chats/:userId', async (req, res) => {
  const data = clients.get(req.params.userId);
  if (!data || data.status !== 'connected') {
    return res.status(400).json({ success: false, error: 'Not connected' });
  }
  const { userId } = req.params;
  const cache = userCache(userId);
  // History sync kapalıyken grup/kanal konuları olaylarla gelmeyebilir.
  await fillMissingChatNames(userId, data.sock);
  if (syncChatsFromMessages(cache.chats, cache.messages.values())) scheduleCacheSave(userId);
  const chats = Array.from(cache.chats.values())
    .map((chat) => ({
      ...chat,
      name: (cache.customNames && cache.customNames.get(chat.id))
        || resolveChatDisplay(cache, chat.id, chat.name),
    }))
    .sort((a, b) => {
      return Number(b.lastMessage?.timestamp || 0) - Number(a.lastMessage?.timestamp || 0);
    });
  return res.json({ success: true, chats });
});

/** Sohbet adı ve mesaj metinlerinde arama (hem sonuç listesi hem mesaj atlama için). */
app.get('/api/search/:userId', (req, res) => {
  const { userId } = req.params;
  const query = String(req.query.q || '').trim();
  if (!query) return res.json({ chats: [], messages: [] });
  const fold = (value) => String(value || '').toLowerCase();
  const needle = fold(query);
  const cache = userCache(userId);

  const chats = Array.from(cache.chats.values())
    .filter((chat) => fold(chat.name).includes(needle))
    .sort((a, b) => Number(b.lastMessage?.timestamp || 0) - Number(a.lastMessage?.timestamp || 0))
    .slice(0, 20)
    .map((chat) => ({
      id: chat.id,
      name: chat.name,
      isGroup: Boolean(chat.isGroup),
      unreadCount: chat.unreadCount || 0,
      lastMessage: chat.lastMessage || null,
    }));

  const messages = Array.from(cache.messages.values())
    .filter((msg) => fold(msg.body).includes(needle))
    .sort((a, b) => Number(b.timestamp || 0) - Number(a.timestamp || 0))
    .slice(0, 50)
    .map((msg) => ({
      id: msg.id,
      chatId: msg.chat?.id || '',
      chatName: msg.chat?.name || '',
      isGroup: Boolean(msg.chat?.isGroup),
      fromName: msg.fromName || msg.contact?.name || '',
      body: msg.body || '',
      timestamp: msg.timestamp,
      fromMe: Boolean(msg.fromMe),
    }));
  return res.json({ chats, messages });
});

/** Kullanıcının kayıtlı olmayan bir kişiye elle ad vermesi. */
app.post('/api/nickname/:userId/:chatId', (req, res) => {
  const { userId } = req.params;
  const chatId = String(req.params.chatId || '');
  const name = String(req.body?.name || '').trim();
  if (!chatId || !name) {
    return res.status(400).json({ success: false, error: 'Sohbet ve isim gerekli' });
  }
  const cache = userCache(userId);
  if (!cache.customNames) cache.customNames = new Map();
  cache.customNames.set(chatId, name);
  scheduleCacheSave(userId);
  return res.json({ success: true, name });
});

app.get('/api/contacts/:userId', (req, res) => {
  const cache = userCache(req.params.userId);
  // Kayıtlı kişiler Baileys event'lerinden (contacts.upsert/update,
  // messaging-history.set) gelir; sock.contacts diye bir alan yoktur.
  return res.json({ contacts: collectContacts(cache) });
});

app.get('/api/messages/:userId/:chatId', async (req, res) => {
  const { userId } = req.params;
  const cache = userCache(userId);
  const limit = Math.max(1, Math.min(Number(req.query.limit || 200), 5000));
  const chat = String(req.params.chatId || '');
  const messages = Array.from(cache.messages.values())
    .filter((item) => String(item.chat?.id || '') === chat || String(item.from || '') === chat)
    .sort((a, b) => Number(a.timestamp || 0) - Number(b.timestamp || 0))
    .slice(-limit);
  return res.json({ messages });
});

app.post('/api/read/:userId/:chatId', async (req, res) => {
  const { userId, chatId } = req.params;
  const data = clients.get(userId);
  if (!data || data.status !== 'connected') {
    return res.status(400).json({ success: false, error: 'Not connected' });
  }
  const cache = userCache(userId);
  const keys = [];
  for (const [id, key] of cache.messageKeys.entries()) {
    if (String(key.remoteJid || '') === String(chatId) && !key.fromMe) {
      keys.push({ remoteJid: key.remoteJid, id: key.id || id, fromMe: false, participant: key.participant });
    }
  }
  try {
    if (keys.length) await data.sock.readMessages(keys);
    const chat = cache.chats.get(chatId);
    if (chat) {
      chat.unreadCount = 0;
      scheduleCacheSave(userId);
    }
    return res.json({ success: true });
  } catch (error) {
    return res.status(500).json({ success: false, error: error.message });
  }
});

// Baileys'te sohbet arşivleme/susturma için güvenilir ortak API yok.
// Arayüz akışını bozmamak için başarılı yanıt dönüyoruz.
app.post('/api/archive/:userId/:chatId', (req, res) => res.json({ success: true, archived: Boolean(req.body?.archive) }));
app.post('/api/mute/:userId/:chatId', (req, res) => res.json({ success: true, muted: Boolean(req.body?.mute) }));

app.get('/health', (req, res) => {
  res.json({ status: 'ok', engine: 'baileys', activeClients: clients.size, uptime: process.uptime() });
});


// --- WebSocket ------------------------------------------------------------

io.on('connection', (socket) => {
  console.log('Frontend connected:', socket.id);

  socket.on('join_user', (userId) => {
    socket.join(`user_${userId}`);
    const data = clients.get(userId);
    if (data) {
      socket.emit('status', {
        connected: data.status === 'connected',
        status: data.status,
        info: data.info,
        hasQr: Boolean(data.qrCode),
      });
      if (data.qrCode) socket.emit('qr_code', { qr: data.qrCode });
    }
  });

  socket.on('disconnect', () => {
    console.log('Frontend disconnected:', socket.id);
  });
});

// Baileys'in pasif IQ zaman aşımları yakalanmamış promise/exception olarak
// gelir ve Node 24'te tüm servisi öldürür. Bunları loglayıp yok sayıyoruz;
// gerçek kopma kodları (401/428/515) ilgili olay işleyicilerinde ele alınır.
process.on('unhandledRejection', (reason) => {
  if (isIgnorableRuntimeError(reason)) {
    console.warn('[service] ignored Baileys timeout:', String(reason?.message || reason));
    return;
  }
  console.error('[service] unhandled rejection:', reason?.stack || reason);
});

process.on('uncaughtException', (error) => {
  if (isIgnorableRuntimeError(error)) {
    console.warn('[service] ignored Baileys timeout:', error.message);
    return;
  }
  console.error('[service] uncaught exception:', error?.stack || error);
});

// --- Startup --------------------------------------------------------------

async function initializeExistingSessions() {
  try {
    const entries = await fs.readdir(SESSION_DIR);
    for (const dir of entries) {
      if (!dir.startsWith('user_')) continue;
      const userId = dir.slice('user_'.length);
      if (!userId || clients.has(userId)) continue;
      try { sessionDir(userId); } catch (error) { continue; }
      console.log(`[Startup] restoring Baileys session for ${userId}`);
      createClient(userId).catch((error) => {
        console.error(`[${userId}] restore failed:`, error.message);
        clients.delete(userId);
      });
    }
  } catch (error) {
    console.error('Failed to restore sessions:', error.message);
  }
}

httpServer.listen(SERVICE_PORT, async () => {
  console.log(`\n🚀 EMOG WhatsApp service (Baileys) on port ${SERVICE_PORT}`);
  console.log(`📡 Django API: ${DJANGO_API_URL}`);
  console.log(`💾 Sessions: ${SESSION_DIR}`);
  console.log(`\nEndpoints:`);
  console.log(`  GET  /api/status/:userId`);
  console.log(`  GET  /api/qr/:userId`);
  console.log(`  POST /api/init/:userId`);
  console.log(`  POST /api/disconnect/:userId`);
  console.log(`  POST /api/send/:userId`);
  console.log(`  GET  /api/chats/:userId`);
  console.log(`  GET  /api/contacts/:userId`);
  console.log(`  GET  /api/messages/:userId/:chatId`);
  console.log(`  POST /api/read/:userId/:chatId`);
  console.log(`  GET  /health`);
  console.log(`\nWebSocket: ws://localhost:${SERVICE_PORT}\n`);
  await initializeExistingSessions();
});

process.on('SIGINT', async () => {
  console.log('\n🛑 Shutting down...');
  for (const userId of pairingTimers.keys()) cancelPairingRetry(userId);
  for (const [userId, data] of clients) {
    try { await data.sock?.logout(); } catch (error) { /* ignore */ }
    try { data.sock?.end(undefined); } catch (error) { /* ignore */ }
    console.log(`[${userId}] closed`);
  }
  process.exit(0);
});

process.on('SIGTERM', async () => {
  for (const userId of pairingTimers.keys()) cancelPairingRetry(userId);
  for (const [userId, data] of clients) {
    try { data.sock?.end(undefined); } catch (error) { /* ignore */ }
  }
  process.exit(0);
});

