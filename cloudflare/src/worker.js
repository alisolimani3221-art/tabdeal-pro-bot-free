import { SYMBOL, contiguousTailCount } from "./market.js";
import { diagnoseStream } from "./diagnostics.js";

const MAX_LIMIT = 500;
const INTERVAL_MS = 60_000;

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

// Validate the same closed-minute boundary the Android client applies.
// A row is closed only when its aligned UTC open time is strictly before
// the server's current minute. Never let a current/future row inflate readiness.
function validateClosedRows(rows, serverTimeMs) {
  if (!Number.isSafeInteger(serverTimeMs) || serverTimeMs <= 0 || !Array.isArray(rows)) {
    return { rows: [], contiguous: 0, current_or_future_rows: 0, invalid_timestamp_rows: Array.isArray(rows) ? rows.length : 0, invalid_ohlcv_rows: 0, ordering_valid: false };
  }
  const currentBucket = Math.floor(serverTimeMs / INTERVAL_MS) * INTERVAL_MS;
  const closed = [];
  let currentOrFuture = 0;
  let invalidTimestamp = 0;
  let invalidOhlcv = 0;
  let previous = null;
  let orderingValid = true;
  for (const row of rows) {
    const stamp = row && row.open_time_ms;
    if (!Number.isSafeInteger(stamp) || stamp <= 0 || stamp % INTERVAL_MS !== 0) {
      invalidTimestamp++;
      continue;
    }
    if (previous !== null && stamp <= previous) {
      orderingValid = false;
      break;
    }
    previous = stamp;
    if (stamp >= currentBucket) {
      currentOrFuture++;
      continue;
    }
    const rawValues = [row.open, row.high, row.low, row.close, row.volume];
    const values = rawValues.map(Number);
    const [open, high, low, close, volume] = values;
    if (rawValues.some(value => typeof value === "boolean"
          || !((typeof value === "number" && Number.isFinite(value))
            || (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value)))))
        || !values.every(Number.isFinite)
        || Math.min(open, high, low, close) <= 0
        || volume < 0
        || high < Math.max(open, close, low)
        || low > Math.min(open, close, high)) {
      invalidOhlcv++;
      continue;
    }
    closed.push(row);
  }
  if (!orderingValid) {
    return { rows: [], contiguous: 0, current_or_future_rows: currentOrFuture, invalid_timestamp_rows: invalidTimestamp, ordering_valid: false };
  }
  return {
    rows: closed,
    contiguous: contiguousTailCount(closed),
    current_or_future_rows: currentOrFuture,
    invalid_timestamp_rows: invalidTimestamp,
    invalid_ohlcv_rows: invalidOhlcv,
    ordering_valid: true,
  };
}

export default {
  async fetch(request, env) {
    if (request.method !== "GET") {
      return new Response(JSON.stringify({ error: "method_not_allowed", allowed: ["GET"] }), {
        status: 405,
        headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "allow": "GET" },
      });
    }
    const url = new URL(request.url);
    if (url.pathname === "/health") {
      const id = env.BTC_CANDLES.idFromName(SYMBOL);
      return env.BTC_CANDLES.get(id).fetch("https://do.internal/health");
    }
    if (url.pathname === "/paper/state") {
      const id = env.BTC_CANDLES.idFromName(SYMBOL);
      return env.BTC_CANDLES.get(id).fetch("https://do.internal/paper/state");
    }
    if (url.pathname === "/diagnostics") {
      const id = env.BTC_CANDLES.idFromName(SYMBOL);
      const response = await env.BTC_CANDLES.get(id).fetch("https://do.internal/health");
      if (!response.ok) return response;
      const health = await response.json();
      return json({ ...health, diagnosis: diagnoseStream(health) });
    }
    if (url.pathname === `/v1/markets/${SYMBOL}/snapshot`) {
      if (url.searchParams.get("interval") !== "1m") return json({ error: "unsupported_interval", supported: ["1m"] }, 400);
      const rawLimit = url.searchParams.get("limit") ?? "100";
      if (!/^\d+$/.test(rawLimit)) return json({ error: "invalid_limit" }, 400);
      const limit = Number(rawLimit);
      if (limit < 1 || limit > MAX_LIMIT) return json({ error: "limit_out_of_range", max: MAX_LIMIT }, 400);
      const id = env.BTC_CANDLES.idFromName(SYMBOL);
      const response = await env.BTC_CANDLES.get(id).fetch(`https://do.internal/candles?limit=${limit}`);
      if (!response.ok) return response;
      const payload = await response.json();
      const rawRows = payload && Array.isArray(payload.candles) ? payload.candles : null;
      if (!rawRows) return json({ error: "invalid_candle_snapshot" }, 502);

      const serverTime = payload.server_time_ms;
      const validated = validateClosedRows(rawRows, serverTime);
      const rows = validated.rows;
      const contiguous = validated.contiguous;
      const lastTrade = payload.last_trade_time_ms;
      const forming = payload.forming_candle;
      const lastClosedOpen = rows.length ? rows[rows.length - 1].open_time_ms : null;
      const formingOpen = forming && forming.open_time_ms;
      const firstTrade = forming && forming.first_trade_time_ms;
      const formingLastTrade = forming && forming.last_trade_time_ms;
      const tradeAge = Number.isSafeInteger(serverTime) && Number.isSafeInteger(lastTrade)
        ? serverTime - lastTrade : null;
      const liveTradeFresh = tradeAge !== null && tradeAge >= -5_000 && tradeAge <= 30_000;
      const currentBucket = Number.isSafeInteger(serverTime)
        ? Math.floor(serverTime / INTERVAL_MS) * INTERVAL_MS : null;
      const formingValid = Number.isSafeInteger(formingOpen)
        && Number.isSafeInteger(firstTrade)
        && Number.isSafeInteger(formingLastTrade)
        && lastClosedOpen !== null
        && formingOpen === lastClosedOpen + INTERVAL_MS
        && formingOpen === currentBucket
        && forming.partial === false
        && formingOpen <= firstTrade
        && firstTrade <= formingLastTrade
        && formingLastTrade < formingOpen + INTERVAL_MS
        && lastTrade === formingLastTrade;
      const ready = validated.ordering_valid
        && contiguous >= 23
        && payload.upstream_connected === true
        && formingValid
        && liveTradeFresh;
      return json({
        ...payload,
        candles: rows,
        required_closed_candles: 23,
        raw_candle_count: rawRows.length,
        validated_closed_candle_count: rows.length,
        contiguous_closed_candles: contiguous,
        excluded_current_or_future_candles: validated.current_or_future_rows,
        invalid_timestamp_candles: validated.invalid_timestamp_rows,
        invalid_ohlcv_candles: validated.invalid_ohlcv_rows,
        snapshot_order_valid: validated.ordering_valid,
        ready,
        last_closed_open_time_ms: lastClosedOpen,
      });
    }
    if (url.pathname === `/v1/markets/${SYMBOL}/candles`) {
      if (url.searchParams.get("interval") !== "1m") return json({ error: "unsupported_interval", supported: ["1m"] }, 400);
      const rawLimit = url.searchParams.get("limit") ?? "100";
      if (!/^\d+$/.test(rawLimit)) return json({ error: "invalid_limit" }, 400);
      const limit = Number(rawLimit);
      if (limit < 1 || limit > MAX_LIMIT) return json({ error: "limit_out_of_range", max: MAX_LIMIT }, 400);
      const id = env.BTC_CANDLES.idFromName(SYMBOL);
      return env.BTC_CANDLES.get(id).fetch(`https://do.internal/candles?limit=${limit}`);
    }
    if (url.pathname === `/v1/markets/${SYMBOL}/readiness`) {
      const id = env.BTC_CANDLES.idFromName(SYMBOL);
      return env.BTC_CANDLES.get(id).fetch("https://do.internal/readiness");
    }
    return json({ error: "not_found" }, 404);
  },
  async scheduled(_event, env, ctx) {
    const id = env.BTC_CANDLES.idFromName(SYMBOL);
    ctx.waitUntil(env.BTC_CANDLES.get(id).fetch("https://do.internal/tick", { method: "POST" }));
  },
};
