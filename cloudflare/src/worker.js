import { SYMBOL } from "./market.js";
import { diagnoseStream } from "./diagnostics.js";
import { mergeCandleSets } from "./candle-merge.js";

const MAX_LIMIT = 500;
const STREAMS = ["primary", "backup"];

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

function getStreamStub(env, stream) {
  const name = stream === "primary" ? SYMBOL : `${SYMBOL}:backup`;
  return env.BTC_CANDLES.get(env.BTC_CANDLES.idFromName(name));
}

async function readStream(env, stream, path) {
  try {
    const response = await getStreamStub(env, stream).fetch(`https://do.internal${path}`);
    if (!response.ok) return { ok: false, error: `http_${response.status}` };
    return { ok: true, data: await response.json() };
  } catch (error) {
    return { ok: false, error: error?.name || "stream_fetch_failed" };
  }
}

async function readBoth(env, path) {
  const entries = await Promise.all(STREAMS.map(async (stream) => [stream, await readStream(env, stream, path)]));
  return Object.fromEntries(entries);
}

function aggregateHealth(results, now = Date.now()) {
  const streams = Object.fromEntries(STREAMS.map((name) => [name,
    results[name]?.ok ? results[name].data : { upstream: "unavailable", fetch_error: results[name]?.error || "unknown" }
  ]));
  const healthy = STREAMS.filter((name) => streams[name].upstream === "connected");
  const connecting = STREAMS.some((name) => streams[name].upstream === "connecting");
  const latestTrade = STREAMS.map((name) => streams[name].last_accepted_trade_time_ms)
    .filter(Number.isSafeInteger);
  const primary = streams.primary;
  return {
    service: "tabdeal-btc-candle-ingest",
    mode: "read_only",
    trading_enabled: false,
    symbol: SYMBOL,
    upstream: healthy.length ? "connected" : connecting ? "connecting" : "disconnected",
    last_accepted_trade_time_ms: latestTrade.length ? Math.max(...latestTrade) : null,
    last_error: healthy.length ? null : STREAMS.map((name) => streams[name].last_error || streams[name].fetch_error).find(Boolean) || null,
    reconnect_failures: Math.max(0, ...STREAMS.map((name) => Number(streams[name].reconnect_failures) || 0)),
    current_candle_partial: healthy.some((name) => streams[name].current_candle_partial === false) ? false : null,
    socket_diagnostics: primary.socket_diagnostics || {},
    streams,
    stream_diagnoses: Object.fromEntries(STREAMS.map((name) => [name,
      streams[name].upstream === "unavailable" ? null : diagnoseStream(streams[name], now)
    ])),
    server_time_ms: now
  };
}

async function readMergedCandles(env, limit) {
  const results = await readBoth(env, `/candles?limit=${limit}`);
  const available = STREAMS.filter((name) => results[name].ok);
  if (!available.length) return { ok: false, results };
  const allMerged = mergeCandleSets(
    results.primary.ok ? results.primary.data.candles : [],
    results.backup.ok ? results.backup.data.candles : []
  );
  // Apply the requested limit to the union of valid candles and quarantined
  // conflict minutes. Using the first surviving candle as the cutoff loses
  // every conflict when all returned minutes are quarantined.
  const returnedTimes = [...new Set([
    ...allMerged.candles.map((row) => row.open_time_ms),
    ...allMerged.conflicts.map((row) => row.open_time_ms)
  ])].sort((a, b) => a - b);
  const cutoff = returnedTimes.length > limit ? returnedTimes[returnedTimes.length - limit] : -Infinity;
  const candles = allMerged.candles.filter((row) => row.open_time_ms >= cutoff);
  const conflicts = allMerged.conflicts.filter((row) => row.open_time_ms >= cutoff);
  let contiguous = candles.length ? 1 : 0;
  for (let i = candles.length - 1; i > 0; i--) {
    if (candles[i].open_time_ms - candles[i - 1].open_time_ms !== 60_000) break;
    contiguous += 1;
  }
  const merged = { ...allMerged, candles, conflicts, contiguous_closed_candles: contiguous };
  return { ok: true, merged, results };
}

function sourceReady(health, now = Date.now()) {
  return STREAMS.filter((name) => {
    const stream = health.streams[name];
    return stream.upstream === "connected" &&
      stream.current_candle_partial === false &&
      Number.isSafeInteger(stream.last_accepted_trade_time_ms) &&
      now - stream.last_accepted_trade_time_ms <= 30_000;
  });
}

function selectLiveSnapshot(results, allowedSources = STREAMS, now = Date.now()) {
  const valid = [];
  for (const name of allowedSources) {
    const result = results[name];
    const data = result?.ok ? result.data : null;
    const candle = data?.forming_candle;
    const serverTime = data?.server_time_ms;
    const lastTrade = data?.last_trade_time_ms;
    const price = data?.last_price;
    if (!data || data.upstream_connected !== true || !candle ||
        candle.partial !== false || !Number.isSafeInteger(serverTime) ||
        !Number.isSafeInteger(lastTrade) || !Number.isFinite(price) || price <= 0) continue;
    const openTime = candle.open_time_ms;
    const firstTrade = candle.first_trade_time_ms;
    const candleLastTrade = candle.last_trade_time_ms;
    const values = [candle.open, candle.high, candle.low, candle.close, candle.volume];
    if (!Number.isSafeInteger(openTime) || openTime % 60_000 !== 0 ||
        openTime !== Math.floor(serverTime / 60_000) * 60_000 ||
        !Number.isSafeInteger(firstTrade) || !Number.isSafeInteger(candleLastTrade) ||
        firstTrade < openTime || candleLastTrade < firstTrade ||
        candleLastTrade >= openTime + 60_000 || lastTrade !== candleLastTrade ||
        serverTime - lastTrade > 30_000 || serverTime - lastTrade < -5_000 ||
        !values.every((value) => Number.isFinite(value) && value > 0)) continue;
    const [open, high, low, close, volume] = values;
    if (low > Math.min(open, close) || high < Math.max(open, close) ||
        low > high || Math.abs(price - close) > Math.max(1e-8, Math.abs(close) * 1e-8)) continue;
    valid.push({
      source: name,
      forming_candle: { open_time_ms: openTime, open, high, low, close, volume,
        first_trade_time_ms: firstTrade, last_trade_time_ms: candleLastTrade,
        partial: false, source_session: candle.source_session || null },
      last_price: price,
      last_trade_time_ms: lastTrade,
      upstream_connected: true,
      server_time_ms: serverTime
    });
  }
  const selected = valid.find((item) => item.source === "primary") || valid[0] || null;
  return selected ? { ...selected, ready_sources: valid.map((item) => item.source) } : null;
}

function diagnoseRedundantStreams(health, now = Date.now()) {
  const ready = sourceReady(health, now);
  const names = STREAMS.filter((name) => health.streams[name].upstream === "connected");
  if (ready.length === 2) {
    return {
      code: "redundant_streams_healthy",
      title: "هر دو جریان مستقل دادهٔ تازه و معتبر دریافت می‌کنند",
      certainty: "high",
      evidence: ["جریان اصلی و پشتیبان هر دو متصل‌اند.", "آخرین معامله هر دو جریان تازه است.", "کندل جاری هر دو جریان کامل و قابل اتکا علامت‌گذاری شده است."],
      recommended_action: "جمع‌آوری ادامه یابد؛ در صورت بروز اختلاف کندل‌ها، دقیقهٔ متعارض از آمادگی حذف شود."
    };
  }
  if (ready.length === 1) {
    const active = ready[0];
    const other = active === "primary" ? "backup" : "primary";
    return {
      code: "redundancy_degraded",
      title: "فقط یک جریان آماده است؛ دریافت داده ادامه دارد اما افزونگی کاهش یافته است",
      certainty: "high",
      evidence: ["جریان آماده: " + active, "وضعیت جریان دیگر: " + health.streams[other].upstream],
      recommended_action: "جریان سالم را قطع نکنید؛ علت اختلال جریان دوم را از تشخیص مستقل همان جریان بررسی کنید."
    };
  }
  return {
    code: "no_ready_stream",
    title: "هیچ‌یک از دو جریان در حال حاضر شرایط آمادگی را ندارد",
    certainty: names.length ? "medium" : "high",
    evidence: STREAMS.map((name) => {
      const diagnosis = health.stream_diagnoses[name];
      return name + ": " + (diagnosis?.title || health.streams[name].upstream);
    }),
    recommended_action: "علت هر جریان جداگانه بررسی شود؛ تا دریافت ۲۳ کندل پیوسته و معاملهٔ تازه، readiness فعال نشود."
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
    if (url.pathname === "/health" || url.pathname === "/diagnostics") {
      const results = await readBoth(env, "/health");
      if (!STREAMS.some((name) => results[name].ok)) return json({ error: "all_streams_unavailable", streams: results }, 503);
      const health = aggregateHealth(results);
      return url.pathname === "/diagnostics"
        ? json({ ...health, diagnosis: diagnoseRedundantStreams(health), redundant_streams: true })
        : json({ ...health, redundant_streams: true });
    }
    if (url.pathname === `/v1/markets/${SYMBOL}/candles`) {
      if (url.searchParams.get("interval") !== "1m") return json({ error: "unsupported_interval", supported: ["1m"] }, 400);
      const rawLimit = url.searchParams.get("limit") ?? "100";
      if (!/^\d+$/.test(rawLimit)) return json({ error: "invalid_limit" }, 400);
      const limit = Number(rawLimit);
      if (limit < 1 || limit > MAX_LIMIT) return json({ error: "limit_out_of_range", max: MAX_LIMIT }, 400);
      const result = await readMergedCandles(env, limit);
      if (!result.ok) return json({ error: "all_streams_unavailable" }, 503);
      const live = selectLiveSnapshot(result.results);
      return json({ symbol: SYMBOL, interval: "1m", ordering: "ascending",
        candles: result.merged.candles, conflicts: result.merged.conflicts,
        source_conflicts: result.merged.source_conflicts,
        rejected: result.merged.rejected, sources: Object.fromEntries(STREAMS.map((name) => [name, result.results[name].ok ? "available" : result.results[name].error])),
        forming_candle: live?.forming_candle || null,
        last_price: live?.last_price ?? null,
        last_trade_time_ms: live?.last_trade_time_ms ?? null,
        upstream_connected: Boolean(live),
        live_source: live?.source || null,
        server_time_ms: live?.server_time_ms || Date.now()
      });
    }
    if (url.pathname === `/v1/markets/${SYMBOL}/readiness`) {
      const [healthResults, candleResult] = await Promise.all([
        readBoth(env, "/health"), readMergedCandles(env, MAX_LIMIT)
      ]);
      if (!STREAMS.some((name) => healthResults[name].ok) || !candleResult.ok) {
        return json({ error: "insufficient_stream_data" }, 503);
      }
      const health = aggregateHealth(healthResults);
      const readySources = sourceReady(health);
      const contiguous = candleResult.merged.contiguous_closed_candles;
      const lastClosedOpen = candleResult.merged.candles.length
        ? candleResult.merged.candles[candleResult.merged.candles.length - 1].open_time_ms : null;
      const live = selectLiveSnapshot(candleResult.results, readySources);
      const adjacentLive = Boolean(live && Number.isSafeInteger(lastClosedOpen) &&
        live.forming_candle.open_time_ms === lastClosedOpen + 60_000);
      return json({
        symbol: SYMBOL, interval: "1m", required_closed_candles: 23,
        contiguous_closed_candles: contiguous,
        ready: contiguous >= 23 && adjacentLive,
        upstream_connected: adjacentLive,
        ready_sources: adjacentLive ? live.ready_sources : [],
        last_accepted_trade_time_ms: adjacentLive ? live.last_trade_time_ms : health.last_accepted_trade_time_ms,
        forming_candle: adjacentLive ? live.forming_candle : null,
        last_price: adjacentLive ? live.last_price : null,
        last_trade_time_ms: adjacentLive ? live.last_trade_time_ms : null,
        server_time_ms: live?.server_time_ms || Date.now(),
        live_source: adjacentLive ? live.source : null,
        conflict_count: candleResult.merged.conflicts.length,
        source_conflict_count: candleResult.merged.source_conflicts.length,
        rejected: candleResult.merged.rejected,
        last_closed_open_time_ms: lastClosedOpen
      });
    }
    return json({ error: "not_found" }, 404);
  },
  async scheduled(_event, env, ctx) {
    for (const stream of STREAMS) {
      ctx.waitUntil(getStreamStub(env, stream).fetch("https://do.internal/tick", { method: "POST" }));
    }
  },
};
