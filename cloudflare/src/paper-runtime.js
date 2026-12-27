"use strict";

import { analyzeLiveOneMinute, prepareLiveMarketSnapshot } from "./strategy.js";

function candleTime(row) {
  const value = Array.isArray(row) ? Number(row[0]) : Number(row?.open_time_ms);
  return Number.isSafeInteger(value) ? value : null;
}

export function isServerPaperSnapshotReady(payload, now = Date.now()) {
  if (!payload || typeof payload !== "object" || payload.symbol !== "BTC_USDT" ||
      payload.interval !== "1m" || payload.upstream_connected !== true || payload.reconnect_check_pending === true ||
      !Array.isArray(payload.candles) || payload.candles.length < 23 ||
      !payload.forming_candle) return false;
  // Only the active 23-candle decision window must be contiguous. Older
  // reconnect gaps outside that window are historical and must not block recovery.
  const rows = payload.candles.slice(-23);
  const times = rows.map(candleTime);
  if (times.some(t => t === null)) return false;
  for (let i = 1; i < times.length; i++) if (times[i] - times[i-1] !== 60_000) return false;
  const forming = payload.forming_candle;
  const formingOpen = Number(forming.open_time_ms);
  const firstTrade = Number(forming.first_trade_time_ms);
  const lastTradeInCandle = Number(forming.last_trade_time_ms);
  const serverTime = Number(payload.server_time_ms);
  const lastTrade = Number(payload.last_trade_time_ms);
  if (!Number.isSafeInteger(formingOpen) || formingOpen !== times[times.length-1] + 60_000 ||
      !Number.isSafeInteger(firstTrade) || !Number.isSafeInteger(lastTradeInCandle) ||
      firstTrade < formingOpen || firstTrade >= formingOpen + 60_000 ||
      lastTradeInCandle < firstTrade || lastTradeInCandle >= formingOpen + 60_000 ||
      lastTrade !== lastTradeInCandle || !Number.isSafeInteger(serverTime) ||
      !Number.isSafeInteger(lastTrade) || serverTime - lastTrade < -5_000 ||
      serverTime - lastTrade > 30_000 || !Number.isFinite(now)) return false;
  if (payload.contiguous_closed_candles !== undefined &&
      Number(payload.contiguous_closed_candles) < 23) return false;
  return true;
}

export function buildPaperCandidate(payload, livePrice, now = Date.now()) {
  if (!isServerPaperSnapshotReady(payload, now)) return null;
  const candles = [...payload.candles, payload.forming_candle];
  const technical = analyzeLiveOneMinute(candles);
  const lastClosedOpen = candleTime(payload.candles[payload.candles.length - 1]);
  if (lastClosedOpen === null || technical.closed_candles < 23) return null;
  return prepareLiveMarketSnapshot({
    ...technical,
    symbol: "BTC_USDT",
    candle_open_time: lastClosedOpen,
    signal_price: technical.price,
  }, livePrice);
}
