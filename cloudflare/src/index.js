import { DurableObject } from "cloudflare:workers";
import { createBtcCandleDurableObjectClass } from "./durable-object.js";
import { SYMBOL, INTERVAL_MS, parseTradeMessage, newCandle, applyTradeToCandle, contiguousTailCount, canCertifyCompleteMinute } from "./market.js";

const UPSTREAM_URL = "wss://api1.tabdeal.org/special_margin/broadcast/";
const ROTATE_AFTER_MS = 10 * 60_000;
const BASE_BACKOFF_MS = 5_000;
const MAX_BACKOFF_MS = 5 * 60_000;
const REQUIRED_CANDLES = 23;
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
    if (url.pathname === `/v1/markets/${SYMBOL}/candles`) {
      if (url.searchParams.get("interval") !== "1m") return json({ error: "unsupported_interval", supported: ["1m"] }, 400);
      const rawLimit = url.searchParams.get("limit") ?? "100";
      if (!/^\\d+$/.test(rawLimit)) return json({ error: "invalid_limit" }, 400);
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

export const BtcCandleDurableObject = createBtcCandleDurableObjectClass(DurableObject);
