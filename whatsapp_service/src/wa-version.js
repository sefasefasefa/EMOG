/**
 * WhatsApp Web sürümü Baileys içinde sabit kodlanmış olabilir. WhatsApp
 * sunucuları eski WEB sürümlerini yeni cihaz kaydında reddettiği için
 * (Baileys issue #2364), güncel sürümü başlangıçta çekip sokete veriyoruz.
 * Çekilemezse Baileys'in kendi varsayılanı kullanılır.
 */
const { fetchLatestBaileysVersion } = require('@whiskeysockets/baileys');

const VERSION_TTL_MS = 12 * 60 * 60 * 1000;
let cachedVersion = null;
let fetchedAt = 0;

function resetVersionCache() {
  cachedVersion = null;
  fetchedAt = 0;
}

async function getWhatsAppVersion(options = {}) {
  const now = options.now ?? Date.now();
  const fetcher = options.fetcher || fetchLatestBaileysVersion;
  if (cachedVersion && now - fetchedAt < VERSION_TTL_MS) return cachedVersion;
  try {
    const result = await fetcher();
    const version = result?.version;
    if (Array.isArray(version) && version.length === 3 && version.every((n) => Number.isFinite(n))) {
      cachedVersion = version;
      fetchedAt = now;
      return cachedVersion;
    }
  } catch (error) {
    // Ağ yoksa eski davranış korunur.
  }
  return null;
}

module.exports = { getWhatsAppVersion, VERSION_TTL_MS, resetVersionCache };
