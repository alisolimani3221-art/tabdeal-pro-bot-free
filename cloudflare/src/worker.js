import { SYMBOL, contiguousTailCount } from "./market.js";
import { diagnoseStream } from "./diagnostics.js";

const MAX_LIMIT = 500;
function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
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
      // Diagnose from the stable health route so an already-running older DO
      // instance does not need to be interrupted just to expose new diagnostics.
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
      // Read the established /candles route once. Derive readiness from that
      // exact payload so legacy long-lived DO instances need no code restart.
      const response = await env.BTC_CANDLES.get(id).fetch(`https://do.internal/candles?limit=${limit}`);
      if (!response.ok) return response;
      const payload = await response.json();
      const rows = payload && Array.isArray(payload.candles) ? payload.candles : null;
      if (!rows) return json({ error: "invalid_candle_snapshot" }, 502);
      const contiguous = contiguousTailCount(rows);
      const serverTime = payload.server_time_ms;
      const lastTrade = payload.last_trade_time_ms;
      const forming = payload.forming_candle;
      const lastClosedOpen = rows.length ? rows[rows.length - 1].open_time_ms : null;
      const formingOpen = forming && forming.open_time_ms;
      const firstTrade = forming && forming.first_trade_time_ms;
      const formingLastTrade = forming && forming.last_trade_time_ms;
      const tradeAge = Number.isSafeInteger(serverTime) && Number.isSafeInteger(lastTrade)
        ? serverTime - lastTrade : null;
      const liveTradeFresh = tradeAge !== null && tradeAge >= -5_000 && tradeAge <= 30_000;
      const formingValid = Number.isSafeInteger(formingOpen)
        && Number.isSafeInteger(firstTrade)
        && Number.isSafeInteger(formingLastTrade)
        && lastClosedOpen !== null
        && formingOpen === lastClosedOpen + 60_000
        && forming.partial === false
        && formingOpen <= firstTrade
        && firstTrade <= formingLastTrade
        && formingLastTrade < formingOpen + 60_000
        && lastTrade === formingLastTrade;
      const ready = contiguous >= 23
        && payload.upstream_connected === true
        && formingValid
        && liveTradeFresh;
      return json({
        ...payload,
        required_closed_candles: 23,
        contiguous_closed_candles: contiguous,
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
