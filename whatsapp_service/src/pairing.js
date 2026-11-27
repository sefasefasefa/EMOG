/**
 * Pairing zamanlama ve Baileys kopma kodları için saf yardımcılar.
 * Soket/session tutmaz; index.js bu fonksiyonları kullanır.
 */
const { randomBytes } = require('crypto');
const {
  DisconnectReason,
  S_WHATSAPP_NET,
  aesEncryptCTR,
  bytesToCrockford,
  derivePairingCodeKey,
  getBinaryNodeChild,
  getBinaryNodeChildBuffer,
  getPlatformId,
  jidEncode,
} = require('@whiskeysockets/baileys');

/**
 * WhatsApp pairing-code sunucusu companion_platform_display alanını
 * doğruluyor; marka/işletim sistemi adı içeren değerler 400 bad-request ile
 * reddediliyor. Upstream ölçümlerinde kabul edilen tek değer "Chrome (Windows)".
 */
const COMPANION_PLATFORM_DISPLAY = 'Chrome (Windows)';

const PAIR_MAX_ATTEMPTS = 5;
const PAIR_CODE_TTL_MS = 120000;
const PAIR_READY_TIMEOUT_MS = 10000;
const PAIR_CODE_TIMEOUT_MS = 15000;
// Kademeli gecikme: WhatsApp geçici engelini tetiklememek için denemeler
// arası süre uzatılır. Son denemeden sonra retry yok.
const PAIR_RETRY_DELAYS_MS = [15000, 60000, 300000, 900000];

// Baileys dokümanlarına göre tam geçmiş yalnızca macOS Desktop profiliyle
// gelir: syncFullHistory açıkken webSubPlatform DARWIN olarak bildirilir ve
// telefon FULL history sync gönderir. Ubuntu/WEB_BROWSER yalnızca RECENT
// dilimi veriyor; Windows/WIN32 ise bu kurulumda 428 ile reddediliyor.
// Profil cihaz kaydına sabitlenir: eşleştirme ve sonraki açılışlar aynı
// profili kullanmalı, aksi halde WA bağlantıyı kapatır.
const BROWSER_PROFILES = [
  ['Mac OS', 'Desktop', '14.4.1'],
];

function browserProfileForAttempt(attempt) {
  const index = (Math.max(1, Number(attempt) || 1) - 1) % BROWSER_PROFILES.length;
  return BROWSER_PROFILES[index];
}

/** Kalıcı oturumların eşleşme sırasında kullanılan profili koruması. */
function persistentBrowserProfile() {
  return browserProfileForAttempt(1);
}

/** Bir promise'i süre sınırına sokar ve timer'ı her durumda temizler. */
function withTimeout(promise, ms, message) {
  let timer;
  const limit = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), ms);
  });
  return Promise.race([Promise.resolve(promise), limit]).finally(() => clearTimeout(timer));
}

/** Soketin websocket'i gerçekten açılana kadar (kısa aralıklarla) bekler. */
function waitForSocketReady(sock, timeoutMs = PAIR_READY_TIMEOUT_MS) {
  return new Promise((resolve) => {
    if (!sock) return resolve(false);
    const started = Date.now();
    const check = () => {
      if (sock.ws && sock.ws.isOpen === true) return resolve(true);
      if (Date.now() - started >= timeoutMs) return resolve(false);
      setTimeout(check, 50);
    };
    check();
  });
}

/**
 * Telefon "Bağlı Cihazlar" ekranını açtığında WhatsApp, içinde kriptografik
 * alanlar olmayan bir link_code_companion_reg bildirimi gönderir. Baileys
 * 6.7.24 bu bildirimi tam kayıt cevabı sanıp toRequiredBuffer(undefined)
 * çağırır ve pairing akışını bozar (upstream PR #2602). Eksik bildirimi
 * işleyiciye ulaştırmadan ayıklarız. Baileys aynı node'u birden fazla
 * CB:notification deseniyle yaydığı için tanılama ve ACK bir kez yapılır.
 */
function installPairingNotificationGuard(sock, hooks = {}) {
  const ws = sock?.ws;
  if (!ws || typeof ws.emit !== 'function' || ws.__emogPairingGuard) return () => {};
  const originalEmit = ws.emit;
  const seen = new WeakSet();
  ws.__emogPairingGuard = true;
  ws.emit = function (event, ...args) {
    const node = args[0];
    if (typeof event === 'string' && event.startsWith('CB:notification') && node?.tag === 'notification') {
      let incomplete = false;
      if (node.attrs?.type === 'link_code_companion_reg') {
        const reg = getBinaryNodeChild(node, 'link_code_companion_reg');
        incomplete = !reg || !getBinaryNodeChildBuffer(reg, 'primary_identity_pub');
      }
      if (!seen.has(node)) {
        seen.add(node);
        hooks.onNotification?.(node);
        if (incomplete) {
          hooks.onIncomplete?.(node);
          // Baileys normalde handleNotification içinde bu ACK'i gönderir;
          // bildirimi biz yuttuğumuz için aynı davranışı burada tekrarlıyoruz.
          try {
            Promise.resolve(sock?.sendMessageAck?.(node)).catch(() => {});
          } catch (error) { /* ACK başarısızlığı pairing'i bozmasın */ }
        }
      }
      if (incomplete) return true;
    }
    return originalEmit.call(this, event, ...args);
  };
  return () => {
    ws.emit = originalEmit;
    delete ws.__emogPairingGuard;
  };
}

/**
 * Baileys 6.7.24'ün requestPairingCode'u IQ'yu sendNode ile fire-and-forget
 * yazar, kodu yerelde üretip hemen döndürür ve creds.me'i onaydan önce
 * yazar. Sunucu kaydı reddettiğinde kullanıcı ölü bir kod görür ve sonraki
 * tüm soketler 401 loggedOut alır. Bu yüzden kaydı query() ile gönderip
 * yalnızca sunucu onayından sonra kodu/kimliği yayınlıyoruz.
 */
async function requestVerifiedPairingCode(sock, phone, options = {}) {
  const creds = sock?.authState?.creds;
  if (!creds?.pairingEphemeralKeyPair?.public || !creds?.noiseKey?.public) {
    throw new Error('WhatsApp anahtarları hazır değil');
  }
  const browser = options.browser || browserProfileForAttempt(1);
  const platformDisplay = options.platformDisplay || COMPANION_PLATFORM_DISPLAY;
  const pairingCode = options.code || bytesToCrockford(randomBytes(5));
  creds.pairingCode = pairingCode;

  try {
    const salt = randomBytes(32);
    const iv = randomBytes(16);
    const key = await derivePairingCodeKey(pairingCode, salt);
    const encrypted = aesEncryptCTR(creds.pairingEphemeralKeyPair.public, key, iv);
    await sock.query({
      tag: 'iq',
      attrs: {
        to: S_WHATSAPP_NET,
        type: 'set',
        id: sock.generateMessageTag(),
        xmlns: 'md',
      },
      content: [{
        tag: 'link_code_companion_reg',
        attrs: {
          jid: jidEncode(phone, 's.whatsapp.net'),
          stage: 'companion_hello',
          should_show_push_notification: 'true',
        },
        content: [
          {
            tag: 'link_code_pairing_wrapped_companion_ephemeral_pub',
            attrs: {},
            content: Buffer.concat([salt, iv, encrypted]),
          },
          { tag: 'companion_server_auth_key_pub', attrs: {}, content: creds.noiseKey.public },
          { tag: 'companion_platform_id', attrs: {}, content: getPlatformId(browser[1]) },
          { tag: 'companion_platform_display', attrs: {}, content: platformDisplay },
          { tag: 'link_code_pairing_nonce', attrs: {}, content: '0' },
        ],
      }],
    });
  } catch (error) {
    delete creds.pairingCode;
    throw error;
  }

  creds.me = { id: jidEncode(phone, 's.whatsapp.net'), name: '~' };
  sock.ev.emit('creds.update', creds);
  return pairingCode;
}

/**
 * Kod yalnızca soket hazır olduktan sonra istenir; QR el sıkışması
 * başlamadan çağrılan requestPairingCode "Connection Closed" hatası verir.
 */
async function requestPairingCodeWhenReady(sock, phone, opts = {}) {
  const readyTimeoutMs = opts.readyTimeoutMs ?? PAIR_READY_TIMEOUT_MS;
  const codeTimeoutMs = opts.codeTimeoutMs ?? PAIR_CODE_TIMEOUT_MS;
  const ready = await waitForSocketReady(sock, readyTimeoutMs);
  if (!ready) throw new Error('WhatsApp soketi hazır olmadı');
  return withTimeout(
    requestVerifiedPairingCode(sock, phone, opts),
    codeTimeoutMs,
    'Pairing zaman aşımı',
  );
}

/** Baileys DisconnectReason kodunu loglanabilir/label'li hale getirir. */
function describeDisconnect(error) {
  const code = error?.output?.statusCode ?? null;
  if (code === DisconnectReason.loggedOut) {
    return {
      code,
      name: 'loggedOut',
      label: `WhatsApp cihaz kaydını reddetti (${code}). Kod girilmeden önce geliyorsa geçici blok/ağ kaynaklı olabilir: birkaç saat bekleyip VPN/proxy ve ağı kontrol et.`,
    };
  }
  if (code === DisconnectReason.connectionClosed) {
    return { code, name: 'connectionClosed', label: `Bağlantı kapatıldı (${code})` };
  }
  if (code === DisconnectReason.timedOut) {
    return { code, name: 'timedOut', label: `Bağlantı zaman aşımı (${code})` };
  }
  if (code === DisconnectReason.restartRequired) {
    // Baileys 6.x'te 515 restartRequired olarak adlandırılır; stream
    // hatasından sonra gelir. Kullanıcıya ham "Connection Closed" yerine
    // bu açıklama gösterilir.
    return { code, name: 'restartRequired', label: `Stream hatası / yeniden başlatma gerekli (${code})` };
  }
  return {
    code,
    name: 'unknown',
    label: code ? `Bilinmeyen kopma kodu (${code})` : 'Bağlantı kapandı',
  };
}

/** attempt 1-indexli; son denemeden sonra retry yok. */
function pairRetryDelayMs(attempt) {
  return PAIR_RETRY_DELAYS_MS[Number(attempt) - 1] ?? null;
}

/**
 * Baileys'in arka planda gönderdiği pasif IQ istekleri bazen 408 Timed Out
 * üretir ve promise yakalanmadığı için tüm process'i öldürür. Bu hata
 * kullanıcı oturumunu etkilemez; loglanıp yok sayılabilir. 401 gibi gerçek
 * kopma kodları yok sayılmaz.
 */
function isIgnorableRuntimeError(error) {
  const code = error?.output?.statusCode ?? error?.statusCode ?? null;
  if (code === 408) return true;
  const message = String(error?.message || '');
  return /^Timed Out$|Connection Closed|stream error/i.test(message);
}

/**
 * Tam sohbet listesi yalnızca ilk eşleşmede gönderilir. Pairing soketinde
 * geçmiş senkronunu kapatmak kalıcı olarak eksik sohbetlere yol açıyordu;
 * bu yüzden eşleştirme sırasında da açık tutuyoruz.
 */
function socketOptionsForPairing(options) {
  return { ...(options || {}) };
}

/** Baileys'in varsayılan US locale'i yerine numaradan ülke kodu türetir. */
function countryCodeForPhone(phone) {
  const digits = String(phone || '').replace(/\D/g, '');
  if (!digits) return '';
  if (digits.startsWith('90')) return 'TR';
  if (digits.startsWith('1')) return 'US';
  if (digits.startsWith('44')) return 'GB';
  if (digits.startsWith('49')) return 'DE';
  return '';
}

/** Ham Baileys/Boom hatasından okunabilir bağlam çıkarır (sırları dışlamaz). */
function extractDisconnectError(error) {
  let data = '';
  if (error?.data) {
    try {
      data = JSON.stringify(error.data).slice(0, 300);
    } catch (jsonError) {
      data = String(error.data).slice(0, 300);
    }
  }
  return {
    message: String(error?.message || ''),
    statusCode: error?.output?.statusCode ?? null,
    payloadMessage: String(error?.output?.payload?.message || ''),
    data,
  };
}

module.exports = {
  socketOptionsForPairing,
  countryCodeForPhone,
  extractDisconnectError,
  isIgnorableRuntimeError,
  PAIR_MAX_ATTEMPTS,
  PAIR_CODE_TTL_MS,
  PAIR_READY_TIMEOUT_MS,
  PAIR_CODE_TIMEOUT_MS,
  withTimeout,
  waitForSocketReady,
  requestPairingCodeWhenReady,
  requestVerifiedPairingCode,
  installPairingNotificationGuard,
  COMPANION_PLATFORM_DISPLAY,
  describeDisconnect,
  pairRetryDelayMs,
  browserProfileForAttempt,
  persistentBrowserProfile,
};
