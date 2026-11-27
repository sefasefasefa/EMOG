/**
 * Kullanıcı başına oturum dizinleri ve isteğe bağlı şifreli auth state.
 *
 * Baileys 6.x `useMultiFileAuthState(folder)` imzasında özel fs kabul etmediği
 * için şifreleme, aynı `{ state, saveCreds }` arayüzüyle kendi state
 * uygulamamız yapılarak eklenir. Anahtar yoksa Baileys'in kendi deposu
 * kullanılır; mevcut düz metin oturumları anahtar varken de okunur.
 */
const crypto = require('node:crypto');
const path = require('node:path');
const fs = require('fs-extra');
const {
  useMultiFileAuthState,
  initAuthCreds,
  BufferJSON,
  proto,
} = require('@whiskeysockets/baileys');

const SESSION_DIR = process.env.SESSION_DIR || path.join(__dirname, '..', 'sessions');
const USER_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
const ENCRYPTION_VERSION = 1;

function isValidUserId(userId) {
  return USER_ID_RE.test(String(userId || ''));
}

function sessionDir(userId) {
  const id = String(userId || '');
  if (!isValidUserId(id)) throw new Error('Invalid userId for session path');
  return path.join(SESSION_DIR, `user_${id}`);
}

async function clearSession(userId) {
  await fs.remove(sessionDir(userId));
}

function normalizeKey(value) {
  if (!value) return null;
  if (Buffer.isBuffer(value)) {
    return value.length === 32 ? value : null;
  }
  const text = String(value).trim();
  let buffer;
  try {
    buffer = /^[0-9a-fA-F]{64}$/.test(text)
      ? Buffer.from(text, 'hex')
      : Buffer.from(text, 'base64');
  } catch (error) {
    console.warn('[session-store] encryption key could not be parsed; using plaintext sessions');
    return null;
  }
  if (buffer.length !== 32) {
    console.warn('[session-store] encryption key must be 32 bytes; using plaintext sessions');
    return null;
  }
  return buffer;
}

/** AES-256-GCM; çıktı düz metin JSON görünümünde gizli veri taşımaz. */
function encryptJson(text, keyInput) {
  const key = normalizeKey(keyInput);
  if (!key) return String(text);
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
  const encrypted = Buffer.concat([cipher.update(String(text), 'utf8'), cipher.final()]);
  return JSON.stringify({
    v: ENCRYPTION_VERSION,
    iv: iv.toString('base64'),
    tag: cipher.getAuthTag().toString('base64'),
    data: encrypted.toString('base64'),
  });
}

/**
 * Şifreli payload'ı çözer. Düz metin JSON (anahtar eklenmeden önceki
 * oturumlar) olduğu gibi döndürülür; bozuk/yanlış anahtarlı payload hata verir.
 */
function decryptJson(payload, keyInput) {
  const text = String(payload ?? '');
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch (error) {
    return text;
  }
  if (!parsed || parsed.v !== ENCRYPTION_VERSION || !parsed.iv || !parsed.tag || !parsed.data) {
    return text; // legacy plaintext
  }
  const key = normalizeKey(keyInput);
  if (!key) throw new Error('Encrypted session needs WHATSAPP_SESSION_ENCRYPTION_KEY');
  const decipher = crypto.createDecipheriv('aes-256-gcm', key, Buffer.from(parsed.iv, 'base64'));
  decipher.setAuthTag(Buffer.from(parsed.tag, 'base64'));
  return Buffer.concat([
    decipher.update(Buffer.from(parsed.data, 'base64')),
    decipher.final(),
  ]).toString('utf8');
}

async function restrictSessionPermissions(dirPath) {
  try {
    await fs.chmod(dirPath, 0o700);
    for (const name of await fs.readdir(dirPath)) {
      await fs.chmod(path.join(dirPath, name), 0o600).catch(() => {});
    }
  } catch (error) {
    // Windows / kısıtlı dosya sistemlerinde izin desteği yok; sessiz geç.
  }
}

const fileChains = new Map();
function serializeFile(filePath, task) {
  const previous = fileChains.get(filePath) || Promise.resolve();
  const result = previous.then(task, task);
  fileChains.set(filePath, result.catch(() => {}));
  return result;
}

function fixFileName(file) {
  return String(file || '').replace(/\//g, '__').replace(/:/g, '-');
}

async function createAuthState(sessionPath, keyInput = process.env.WHATSAPP_SESSION_ENCRYPTION_KEY) {
  const key = normalizeKey(keyInput);
  await fs.ensureDir(sessionPath);
  await restrictSessionPermissions(sessionPath);
  if (!key) {
    // Anahtar olmadan şifreli bir oturumu düz metin sanıp açmak, yeni bir
    // kimlik üretip eski creds'i ezmek anlamına gelir; engelle.
    try {
      const text = await fs.readFile(path.join(sessionPath, 'creds.json'), 'utf8');
      const parsed = JSON.parse(text);
      if (parsed?.v === 1 && parsed.iv && parsed.tag && parsed.data) {
        throw new Error('Şifreli oturum için WHATSAPP_SESSION_ENCRYPTION_KEY gerekli');
      }
    } catch (error) {
      if (String(error.message).includes('WHATSAPP_SESSION_ENCRYPTION_KEY')) throw error;
    }
    return useMultiFileAuthState(sessionPath);
  }

  const readFileData = (file) => {
    const filePath = path.join(sessionPath, fixFileName(file));
    return serializeFile(filePath, async () => {
      let text;
      try {
        text = await fs.readFile(filePath, 'utf8');
      } catch (error) {
        return null;
      }
      try {
        return JSON.parse(decryptJson(text, key), BufferJSON.reviver);
      } catch (error) {
        // Sessizce yeni kimlik üretmek kullanıcının WhatsApp oturumunu
        // kaybettirir; anahtar hatası açıkça duyurulur.
        throw new Error(
          `Şifreli oturum okunamadı (${fixFileName(file)}): WHATSAPP_SESSION_ENCRYPTION_KEY eksik veya yanlış`,
        );
      }
    });
  };

  const writeFileData = (data, file) => {
    const filePath = path.join(sessionPath, fixFileName(file));
    return serializeFile(filePath, async () => {
      const plain = JSON.stringify(data, BufferJSON.replacer);
      await fs.writeFile(filePath, encryptJson(plain, key), 'utf8');
      await fs.chmod(filePath, 0o600).catch(() => {});
    });
  };

  const removeFileData = (file) => {
    const filePath = path.join(sessionPath, fixFileName(file));
    return serializeFile(filePath, () => fs.remove(filePath).catch(() => {}));
  };

  const creds = (await readFileData('creds.json')) || initAuthCreds();
  return {
    state: {
      creds,
      keys: {
        get: async (type, ids) => {
          const data = {};
          await Promise.all(ids.map(async (id) => {
            let value = await readFileData(`${type}-${id}.json`);
            if (type === 'app-state-sync-key' && value) {
              value = proto.Message.AppStateSyncKeyData.fromObject(value);
            }
            data[id] = value;
          }));
          return data;
        },
        set: async (data) => {
          const tasks = [];
          for (const category in data) {
            for (const id in data[category]) {
              const value = data[category][id];
              const file = `${category}-${id}.json`;
              tasks.push(value ? writeFileData(value, file) : removeFileData(file));
            }
          }
          await Promise.all(tasks);
        },
        clear: async () => {
          for (const name of await fs.readdir(sessionPath)) {
            if (name !== 'creds.json') await removeFileData(name);
          }
        },
      },
    },
    saveCreds: () => writeFileData(creds, 'creds.json'),
  };
}

module.exports = {
  SESSION_DIR,
  sessionDir,
  isValidUserId,
  clearSession,
  restrictSessionPermissions,
  createAuthState,
  encryptJson,
  decryptJson,
};
