/** Pairing deneme durumunu ve arayüze giden durum alanlarını üretir. */
const { PAIR_CODE_TTL_MS, PAIR_MAX_ATTEMPTS } = require('./pairing');

function createPairingState(attempt = 1, now = Date.now()) {
  return {
    attempt,
    startedAt: now,
    deadlineAt: now + PAIR_CODE_TTL_MS,
    nextRetryAt: null,
    error: null,
    phone: null,
    inFlight: false,
  };
}

function shouldRetry(attempt, maxAttempts = PAIR_MAX_ATTEMPTS) {
  return Number(attempt) < Number(maxAttempts);
}

const RESTART_RECONNECT_DELAY_MS = 1500;

/**
 * Baileys, telefon eşleşmeyi onayladığında `isNewLogin` ile haber verir.
 * Ardından WA sunucusu 515 restartRequired kapatması gönderir; bu bir hata
 * değildir, kaydedilen creds ile hemen yeniden bağlanmak gerekir.
 */
function isPairSuccessUpdate(update) {
  return Boolean(update?.isNewLogin && !update?.qr);
}

function shouldReconnectAfterRestart(code) {
  return Number(code) === 515;
}

/**
 * 401 = WhatsApp cihaz kaydını reddetti. Kod yolunda yeniden denemek işe
 * yaramaz; aynı hesabı QR ile bağlamak bilinen çalışan alternatiftir.
 */
function shouldFallBackToQr(reasonCode, attempt = 1) {
  return Number(reasonCode) === 401 && Number(attempt) >= 1;
}

/** 401 kapanması kod isteği sırasında mı oluştu? (QR geçişi için) */
function hasPendingPairing(entry, contextExists = false) {
  return Boolean(entry?.pairing?.phone || contextExists);
}

function isTerminalFailure(attempt, maxAttempts = PAIR_MAX_ATTEMPTS) {
  return !shouldRetry(attempt, maxAttempts);
}

/** Eski soketin geç kalan olayları yeni oturumu bozmamalı. */
function isCurrentClient(entry, sock, generation) {
  return Boolean(entry && entry.sock === sock && entry.generation === generation);
}

/**
 * Yeniden bağlanma yalnızca güncel soket, kullanıcı kapatmamış ve pairing
 * akışı devam etmiyorsa planlanır.
 */
function shouldScheduleReconnect(entry, sock, generation, autoReconnect) {
  return Boolean(
    autoReconnect
    && isCurrentClient(entry, sock, generation)
    && !entry.manualDisconnect
    && !entry.pairing?.phone,
  );
}

/**
 * Kopma anında tek satırda okunabilir özet: kod üretiminden geçen süre,
 * oturum temizliği, soket nesli, ham kopma kodu ve yeniden bağlanma durumu.
 * Hipotez dayatmaz; yalnızca olayın bağlamını kaydeder.
 */
function buildPairingOutcome(context = {}) {
  return {
    step: 'pairing_outcome',
    level: context.reasonCode === 401 ? 'error' : 'warn',
    detail: {
      sinceRequestMs: context.sinceRequestMs ?? null,
      sinceCodeMs: context.sinceCodeMs ?? null,
      sessionCleaned: Boolean(context.sessionCleaned),
      generation: context.generation ?? null,
      codeGenerated: Boolean(context.codeGenerated),
      reasonCode: context.reasonCode ?? null,
      reasonName: context.reasonName ?? null,
      errorMessage: String(context.errorMessage || ''),
      source: context.source || 'socket_close',
      reconnectScheduled: Boolean(context.reconnectScheduled),
    },
  };
}

function formatPairingOutcome(userId, outcome) {
  const d = outcome.detail;
  return `[${userId}] PAIRING_OUTCOME sinceCode=${d.sinceCodeMs ?? '-'}ms `
    + `sinceRequest=${d.sinceRequestMs ?? '-'}ms sessionCleaned=${d.sessionCleaned} `
    + `gen=${d.generation ?? '-'} codeGenerated=${d.codeGenerated} `
    + `reason=${d.reasonCode ?? '-'}/${d.reasonName ?? '-'} source=${d.source} `
    + `reconnect=${d.reconnectScheduled} error="${d.errorMessage}"`;
}

/** Token yapılandırılmadıysa Django service-config çağrısı gereksiz 401 üretir. */
function canQueryServiceConfig(token) {
  return Boolean(String(token || '').trim());
}

function buildStatusPayload(entry, now = Date.now()) {
  const pairing = entry?.pairing || null;
  return {
    pairingError: pairing?.error ?? entry?.pairingError ?? null,
    retryAttempt: pairing?.attempt ?? entry?.retryAttempt ?? null,
    nextRetryAt: pairing?.nextRetryAt ?? entry?.nextRetryAt ?? null,
    deadlineAt: pairing?.deadlineAt ?? entry?.deadlineAt ?? null,
  };
}

module.exports = {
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
};
