/**
 * Tam sohbet geçmişi için cihaz MACOS platformuyla kaydedilmelidir.
 * Baileys 6.x login node'unda platformu sabit WEB (14) bildirir; macOS
 * Desktop profiliyle birlikte WEB_BROWSER/DARWIN uyumsuzluğu 428 ile
 * sonuçlanır. Enum değerini süreç başında MACOS (24) olarak sabitliyoruz;
 * node_modules dosyası değişmediği için bağımlılık yeniden kurulabilir.
 */
const { proto } = require('@whiskeysockets/baileys');

let originalWebValue = null;

function applyWhatsAppPlatformPatch(
  force = true,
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
 * Platform patch süreç başında uygulanır ve geri alınmaz: cihaz kaydı,
 * yeniden bağlanmalar ve tam geçmiş senkronizasyonu aynı kimlikle devam eder.
 */
function pairingPlatformPlan(pairingMode) {
  return { patchBeforeSocket: false, restoreAfterOpen: false };
}

module.exports = {
  applyWhatsAppPlatformPatch,
  restoreWhatsAppPlatform,
  pairingPlatformPlan,
};
