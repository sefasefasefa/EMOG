/**
 * Baileys 6.x, login node'unda platformu sabit olarak WEB (14) bildirir.
 * WhatsApp sunucuları yeni cihaz kaydında bu değeri reddedip 401
 * "Connection Failure" döndürebiliyor (WhiskeySockets/Baileys #2364).
 * Süreç içinde enum değerini MACOS (24) olarak değiştiriyoruz; dosya
 * node_modules içinde değiştirilmediği için bağımlılık yeniden kurulabilir.
 */
const { proto } = require('@whiskeysockets/baileys');

let originalWebValue = null;

function applyWhatsAppPlatformPatch(
  force = ['1', 'true', 'yes'].includes(String(process.env.WHATSAPP_FORCE_MACOS_PLATFORM || '').toLowerCase()),
) {
  const platforms = proto.ClientPayload.UserAgent.Platform;
  if (originalWebValue === null) originalWebValue = platforms.WEB;
  if (!force || platforms.WEB === platforms.MACOS) {
    return { applied: false, from: platforms.WEB, to: platforms.WEB, forced: Boolean(force) };
  }
  platforms.WEB = platforms.MACOS;
  return { applied: true, from: originalWebValue, to: platforms.MACOS };
}

function restoreWhatsAppPlatform() {
  const platforms = proto.ClientPayload.UserAgent.Platform;
  if (originalWebValue !== null) platforms.WEB = originalWebValue;
}

/**
 * Pairing sırasında MACOS platformuyla cihaz kaydı yapılır; bağlantı açılır
 * açılmaz WEB'e dönülür. Böylece geçmiş senkronizasyonu WEB davranışında
 * kalırken yeni cihaz kaydı WhatsApp tarafından reddedilmez.
 */
function pairingPlatformPlan(pairingMode) {
  // WEB platformu, gerçek Ubuntu/Windows tarayıcı profilleriyle tutarlıdır;
  // MACOS enum'u ile Ubuntu profili bildirmek WA'ın cihaz kaydını reddetmesine
  // yol açabiliyordu. Bu yüzden pairing sırasında platform değiştirilmiyor.
  return { patchBeforeSocket: false, restoreAfterOpen: false };
}

module.exports = {
  applyWhatsAppPlatformPatch,
  restoreWhatsAppPlatform,
  pairingPlatformPlan,
};
