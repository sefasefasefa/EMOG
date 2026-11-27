/**
 * Kullanıcı başına pairing tanılama tamponu.
 * Kod/creds/token asla yazılmaz; telefon numarası maskelenir.
 */
const MAX_EVENTS = 200;
const SENSITIVE_KEYS = /creds|token|password|secret|qr|code|key|authorization/i;
const buffers = new Map();

function maskPhone(phone) {
  const digits = String(phone || '').replace(/\D/g, '');
  if (digits.length <= 4) return '***';
  return `${digits.slice(0, 3)}***${digits.slice(-2)}`;
}

function sanitize(value, depth = 0) {
  if (depth > 4) return '[deep]';
  if (value === null || value === undefined) return value;
  if (typeof value === 'string') return value.slice(0, 500);
  if (typeof value !== 'object') return value;
  if (Array.isArray(value)) return value.slice(0, 20).map((item) => sanitize(item, depth + 1));
  const result = {};
  for (const [key, item] of Object.entries(value)) {
    // Sayısal kopma kodları (401/408/428/515) ve boolean bayraklar
    // gizli veri değildir; tanılamada görünür kalmalı.
    if (typeof item === 'number' || typeof item === 'boolean') {
      result[key] = item;
    } else if (SENSITIVE_KEYS.test(key)) {
      result[key] = '[redacted]';
    } else if (key === 'phone') {
      result[key] = maskPhone(item);
    } else {
      result[key] = sanitize(item, depth + 1);
    }
  }
  return result;
}

function recordDiagnostic(userId, step, level = 'info', detail = {}) {
  const entry = {
    at: new Date().toISOString(),
    step: String(step),
    level,
    detail: sanitize(detail),
  };
  const id = String(userId);
  const list = buffers.get(id) || [];
  list.push(entry);
  if (list.length > MAX_EVENTS) list.splice(0, list.length - MAX_EVENTS);
  buffers.set(id, list);
  if (level === 'error' || level === 'warn') {
    console.log(`[${id}] ${step} (${level}): ${JSON.stringify(entry.detail)}`);
  }
  return entry;
}

function getDiagnostics(userId, limit = 100) {
  const list = buffers.get(String(userId)) || [];
  const size = Math.max(1, Math.min(Number(limit) || 100, MAX_EVENTS));
  return list.slice(-size);
}

function clearDiagnostics(userId) {
  buffers.delete(String(userId));
}

module.exports = {
  MAX_EVENTS,
  maskPhone,
  recordDiagnostic,
  getDiagnostics,
  clearDiagnostics,
};
