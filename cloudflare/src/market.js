export const SYMBOL = "BTC_USDT";
export const INTERVAL_MS = 60_000;
export const MAX_MESSAGE_BYTES = 65_536;
export const MAX_TRADE_AGE_MS = 30_000;
export const MAX_FUTURE_SKEW_MS = 5_000;

function positiveNumber(value) {
  if (typeof value === "boolean" || value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : null;
}

function timestampMs(value, now = Date.now()) {
  if (typeof value === "boolean" || value === null || value === undefined) return null;
  let stamp;
  if (typeof value === "string" && !/^\d+(?:\.\d+)?$/.test(value.trim())) {
    const parsed = Date.parse(value);
    if (!Number.isFinite(parsed) || !/(Z|[+-]\d{2}:?\d{2})$/i.test(value.trim())) return null;
    stamp = parsed;
  } else {
    const n = positiveNumber(value);
    if (n === null) return null;
    stamp = n >= 100_000_000_000 ? Math.trunc(n) : Math.trunc(n * 1000);
  }
  if (!Number.isSafeInteger(stamp) || stamp <= 0 || stamp > now + 5 * 60_000) return null;
  return stamp;
}

function first(obj, keys) {
  for (const key of keys) if (obj[key] !== undefined && obj[key] !== null) return obj[key];
  return null;
}

export function parseTradeMessage(raw, { now = Date.now(), symbol = SYMBOL } = {}) {
  if (typeof raw !== "string") return { ok: false, reason: "non_text_message" };
  if (new TextEncoder().encode(raw).byteLength > MAX_MESSAGE_BYTES) return { ok: false, reason: "message_too_large" };
  let payload;
  try { payload = JSON.parse(raw); } catch { return { ok: false, reason: "invalid_json" }; }
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return { ok: false, reason: "payload_not_object" };
  if (payload.error !== undefined) return { ok: false, reason: "exchange_error" };
  const trade = payload.trade;
  if (!trade || typeof trade !== "object" || Array.isArray(trade)) return { ok: false, reason: "missing_trade_object" };
  const actualSymbol = trade.symbol ?? trade.s ?? payload.symbol;
  if (typeof actualSymbol !== "string" || !/^[A-Za-z0-9]+_USDT$/i.test(actualSymbol)) return { ok: false, reason: "invalid_or_missing_symbol" };
  if (actualSymbol.toUpperCase() !== symbol) return { ok: false, reason: "symbol_mismatch" };
  const price = positiveNumber(first(trade, ["price", "p", "tradePrice", "dealPrice"]));
  const quantity = positiveNumber(first(trade, ["quantity", "qty", "q", "volume", "amount"]));
  const stamp = timestampMs(first(trade, ["timestamp", "time", "T", "tradeTime", "ts", "updated"]), now);
  if (price === null || quantity === null) return { ok: false, reason: "invalid_price_or_quantity" };
  if (stamp === null) return { ok: false, reason: "invalid_timestamp" };
  const age = now - stamp;
  if (age < -MAX_FUTURE_SKEW_MS || age > MAX_TRADE_AGE_MS) return { ok: false, reason: "stale_or_future_trade" };
  let sequence = null;
  if (trade.sequence !== undefined && trade.sequence !== null) {
    if (!Number.isSafeInteger(trade.sequence) || trade.sequence < 0) return { ok: false, reason: "invalid_sequence" };
    sequence = trade.sequence;
  }
  const rawTradeId = first(trade, ["trade_id", "tradeId", "deal_id", "dealId", "id"]);
  const tradeId = rawTradeId === null ? null : String(rawTradeId).slice(0, 128);
  const sideName = trade.side_name == null ? null : String(trade.side_name).trim().toLowerCase();
  return { ok: true, symbol: actualSymbol.toUpperCase(), price, quantity, timestamp_ms: stamp, sequence, trade_id: tradeId, side_name: sideName };
}

export function newCandle(trade, partial = false) {
  return { open_time_ms: Math.floor(trade.timestamp_ms / INTERVAL_MS) * INTERVAL_MS,
    open: trade.price, high: trade.price, low: trade.price, close: trade.price,
    volume: trade.quantity, first_trade_time_ms: trade.timestamp_ms,
    last_trade_time_ms: trade.timestamp_ms, partial,
    // Sequence alone is not a unique trade ID on this feed. Keep a bounded
    // per-candle event signature so a reused sequence with a different
    // timestamp/price/quantity is not silently discarded.
    event_signatures: [eventSignature(trade)] };
}

function eventSignature(trade) {
  return trade.trade_id !== null && trade.trade_id !== undefined
    ? JSON.stringify(["id", trade.trade_id])
    : JSON.stringify(["event", trade.sequence ?? null, trade.timestamp_ms, trade.price, trade.quantity, trade.side_name ?? null]);
}

export function applyTradeToCandle(candle, trade) {
  if (!Array.isArray(candle.event_signatures)) candle.event_signatures = [];
  const signature = eventSignature(trade);
  if (candle.event_signatures.includes(signature)) return { accepted: false, reason: "duplicate_event_signature" };
  candle.high = Math.max(candle.high, trade.price);
  candle.low = Math.min(candle.low, trade.price);
  candle.volume += trade.quantity;
  if (trade.timestamp_ms < candle.first_trade_time_ms) { candle.first_trade_time_ms = trade.timestamp_ms; candle.open = trade.price; }
  if (trade.timestamp_ms >= candle.last_trade_time_ms) { candle.last_trade_time_ms = trade.timestamp_ms; candle.close = trade.price; }
  candle.event_signatures.push(signature);
  if (candle.event_signatures.length > 2048) candle.event_signatures.shift();
  return { accepted: true };
}

export function canCertifyCompleteMinute(previous, nextBucketMs, connectionOpenedAtMs) {
  return Boolean(previous) &&
    nextBucketMs === previous.open_time_ms + INTERVAL_MS &&
    Number.isFinite(connectionOpenedAtMs) &&
    connectionOpenedAtMs < nextBucketMs;
}

export function contiguousTailCount(rows) {
  if (!rows.length) return 0;
  let count = 1;
  for (let i = rows.length - 1; i > 0; i--) {
    if (rows[i].open_time_ms - rows[i - 1].open_time_ms !== INTERVAL_MS) break;
    count++;
  }
  return count;
}
