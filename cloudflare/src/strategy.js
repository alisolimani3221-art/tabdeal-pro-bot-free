"use strict";

// Deterministic JavaScript port of risk_analysis.analyze_live_one_minute.
// Inputs are the server's normalized 1m candle rows. The last row is forming
// and is deliberately excluded from every indicator and zone decision.
export const CANDLE_INTERVAL_MS = 60_000;

function finite(value, name) {
  if (typeof value === "boolean" || value === null || value === undefined) {
    throw new TypeError(`${name} must be a finite number`);
  }
  let raw = String(value).trim();
  const fa = "۰۱۲۳۴۵۶۷۸۹", ar = "٠١٢٣٤٥٦٧٨٩";
  raw = [...raw].map(ch => {
    let i = fa.indexOf(ch); if (i >= 0) return String(i);
    i = ar.indexOf(ch); if (i >= 0) return String(i);
    return ch;
  }).join("");
  raw = raw.replace(/[٬,،]/g, "").replace(/٫/g, ".");
  const n = Number(raw);
  if (!Number.isFinite(n)) throw new TypeError(`${name} must be finite`);
  return n;
}

function candleFields(row) {
  if (Array.isArray(row) && row.length >= 6) {
    return [row[0], row[1], row[2], row[3], row[4], row[5]];
  }
  if (row && typeof row === "object") {
    return [row.open_time_ms, row.open, row.high, row.low, row.close, row.volume];
  }
  throw new TypeError("invalid candle format");
}

function emptyZone() {
  return { zone_confirmed: false, zone_type: null, zone_low: null,
    zone_high: null, zone_distance_atr: null, zone_pivot_open_time: null,
    zone_rejection: false };
}

function candleZoneConfirmation(closed, atr, signal) {
  if (!["BULLISH", "BEARISH"].includes(signal) || closed.length < 7) return emptyZone();
  let rows;
  try {
    rows = closed.map(c => {
      const [t, o, h, l, cl] = candleFields(c);
      const timestamp = finite(t, "zone timestamp");
      const opened = finite(o, "zone OHLC"), high = finite(h, "zone OHLC");
      const low = finite(l, "zone OHLC"), close = finite(cl, "zone OHLC");
      if (Math.min(opened, high, low, close) <= 0 || high < low ||
          !(low <= opened && opened <= high && low <= close && close <= high)) {
        throw new TypeError("invalid zone OHLC");
      }
      return [timestamp, opened, high, low, close];
    });
    atr = finite(atr, "zone ATR");
    if (atr <= 0) return emptyZone();
  } catch { return emptyZone(); }

  const latest = rows[rows.length - 1];
  const [, opened, high, low, close] = latest;
  const body = Math.abs(close - opened);
  const lowerWick = Math.min(opened, close) - low;
  const upperWick = high - Math.max(opened, close);
  const candidates = [];
  const first = Math.max(2, rows.length - 20);
  const lastPivot = rows.length - 3;
  for (let index = first; index < lastPivot; index++) {
    const pivot = rows[index];
    const width = Math.max(atr * 0.20, (pivot[2] - pivot[3]) * 0.15);
    let level, isPivot, zoneLow, zoneHigh, retested, rejected, zoneType;
    if (signal === "BULLISH") {
      level = pivot[3];
      isPivot = [index - 2, index - 1, index + 1, index + 2]
        .every(j => level <= rows[j][3]);
      zoneLow = level; zoneHigh = level + width;
      retested = low <= zoneHigh && close > zoneHigh;
      rejected = close > opened && lowerWick >= Math.max(body * 0.25, atr * 0.03);
      zoneType = "DEMAND";
    } else {
      level = pivot[2];
      isPivot = [index - 2, index - 1, index + 1, index + 2]
        .every(j => level >= rows[j][2]);
      zoneLow = level - width; zoneHigh = level;
      retested = high >= zoneLow && close < zoneLow;
      rejected = close < opened && upperWick >= Math.max(body * 0.25, atr * 0.03);
      zoneType = "SUPPLY";
    }
    if (isPivot && retested && rejected) {
      const distance = Math.abs(close - (signal === "BULLISH" ? zoneHigh : zoneLow)) / atr;
      if (Number.isFinite(distance) && distance <= 1.0) {
        candidates.push([distance, pivot[0], zoneLow, zoneHigh, zoneType]);
      }
    }
  }
  if (!candidates.length) return emptyZone();
  candidates.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  const [distance, pivotTime, zoneLow, zoneHigh, zoneType] = candidates[0];
  return { zone_confirmed: true, zone_type: zoneType, zone_low: zoneLow,
    zone_high: zoneHigh, zone_distance_atr: distance,
    zone_pivot_open_time: Math.trunc(pivotTime), zone_rejection: true };
}

export function analyzeKlines(candles, intervalMs = CANDLE_INTERVAL_MS, maxMissingIntervals = 0) {
  if (!Number.isSafeInteger(intervalMs) || intervalMs <= 0) throw new TypeError("interval_ms must be positive integer");
  if (!Number.isSafeInteger(maxMissingIntervals) || maxMissingIntervals < 0 || maxMissingIntervals > 3) {
    throw new TypeError("max_missing_intervals must be integer from 0 to 3");
  }
  if (!Array.isArray(candles)) throw new TypeError("candles must be an array");
  const closed = candles.slice(0, -1);
  if (closed.length < 20) throw new TypeError("at least 21 candles are required");

  const rows = closed.map(row => {
    const [t, o, h, l, c, v] = candleFields(row);
    const timestamp = finite(t, "open time"), volume = finite(v, "volume");
    const open = finite(o, "open"), high = finite(h, "high");
    const low = finite(l, "low"), close = finite(c, "close");
    if (timestamp < 0 || volume < 0) throw new TypeError("timestamp and volume must be nonnegative");
    if (Math.min(open, high, low, close) <= 0) throw new TypeError("OHLC prices must be positive");
    if (high < low || !(low <= open && open <= high && low <= close && close <= high)) {
      throw new TypeError("inconsistent OHLC range");
    }
    return { timestamp, open, high, low, close, volume };
  });
  const timestamps = rows.map(r => r.timestamp);
  for (let i = 1; i < timestamps.length; i++) {
    if (timestamps[i] <= timestamps[i - 1]) throw new TypeError("candle timestamps must be strictly increasing");
  }
  const deltas = timestamps.slice(1).map((t, i) => t - timestamps[i]);
  if (deltas.length && deltas.every(d => d === deltas[0]) && deltas[0] !== intervalMs) {
    throw new TypeError("candle spacing does not match the requested interval");
  }
  let missingIntervals = 0, gapCount = 0;
  for (const delta of deltas) {
    if (delta % intervalMs) throw new TypeError("candle history spacing is not aligned to the requested interval");
    const missing = delta / intervalMs - 1;
    if (missing) {
      gapCount++; missingIntervals += missing;
      if (missing > maxMissingIntervals || gapCount > 1) {
        throw new TypeError("candle history must be gap-free or contain one bounded gap");
      }
    }
  }

  const closes = rows.map(r => r.close), highs = rows.map(r => r.high), lows = rows.map(r => r.low);
  const sma10 = closes.slice(-10).reduce((a, b) => a + b, 0) / 10;
  const sma20 = closes.slice(-20).reduce((a, b) => a + b, 0) / 20;
  const changes = closes.slice(1).map((v, i) => v - closes[i]);
  let avgGain = changes.slice(0, 14).reduce((s, v) => s + Math.max(v, 0), 0) / 14;
  let avgLoss = changes.slice(0, 14).reduce((s, v) => s + Math.max(-v, 0), 0) / 14;
  for (const change of changes.slice(14)) {
    avgGain = (avgGain * 13 + Math.max(change, 0)) / 14;
    avgLoss = (avgLoss * 13 + Math.max(-change, 0)) / 14;
  }
  const rsi14 = avgGain === 0 && avgLoss === 0 ? 50 :
    avgLoss === 0 ? 100 : avgGain === 0 ? 0 :
    100 - 100 / (1 + avgGain / avgLoss);

  const trueRanges = [];
  for (let i = 1; i < rows.length; i++) {
    trueRanges.push(Math.max(highs[i] - lows[i],
      Math.abs(highs[i] - closes[i - 1]), Math.abs(lows[i] - closes[i - 1])));
  }
  let atr14 = trueRanges.slice(0, 14).reduce((a, b) => a + b, 0) / 14;
  for (const tr of trueRanges.slice(14)) atr14 = (atr14 * 13 + tr) / 14;
  const price = closes[closes.length - 1];
  const signal = price > sma10 && sma10 > sma20 && rsi14 >= 50 && rsi14 < 68 ? "BULLISH" :
    price < sma10 && sma10 < sma20 && rsi14 > 32 && rsi14 <= 50 ? "BEARISH" : "NEUTRAL";
  return { price, candle_open: rows.at(-1).open, candle_high: rows.at(-1).high,
    candle_low: rows.at(-1).low, sma10, sma20, rsi14, atr14, signal,
    closed_candles: rows.length, missing_intervals: missingIntervals, gap_count: gapCount,
    ...candleZoneConfirmation(closed, atr14, signal) };
}

export function analyzeLiveOneMinute(candles) {
  if (!Array.isArray(candles)) return analyzeKlines(candles, CANDLE_INTERVAL_MS, 0);
  return analyzeKlines(candles.slice(-24), CANDLE_INTERVAL_MS, 0);
}


function positive(value) {
  if (typeof value === "boolean" || value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : null;
}

// Direct port of paper_trader.rank_signal. This is the final entry gate;
// 5m/15m confirmations are intentionally not consulted.
export function rankSignal(technical) {
  if (!technical || typeof technical !== "object" || Array.isArray(technical)) return null;
  const signal = technical.signal;
  if (signal !== "BULLISH" && signal !== "BEARISH") return null;
  if (!Number.isSafeInteger(technical.closed_candles) || technical.closed_candles < 23) return null;
  const candleOpenTime = technical.candle_open_time;
  if (!Number.isSafeInteger(candleOpenTime) || candleOpenTime <= 0) return null;
  const symbol = String(technical.symbol ?? "").trim().toUpperCase();
  if (!/^[A-Z0-9]+_?USDT$/.test(symbol)) return null;

  const price = positive(technical.price);
  const signalPrice = positive(technical.signal_price ?? technical.price);
  const sma10 = positive(technical.sma10), sma20 = positive(technical.sma20);
  const atr = positive(technical.atr14);
  if ([price, signalPrice, sma10, sma20, atr].some(v => v === null) ||
      typeof technical.rsi14 === "boolean") return null;
  const rsi = Number(technical.rsi14);
  if (!Number.isFinite(rsi) || rsi < 0 || rsi > 100) return null;
  if (signal === "BULLISH" && sma10 <= sma20) return null;
  if (signal === "BEARISH" && sma10 >= sma20) return null;

  const zoneType = signal === "BULLISH" ? "DEMAND" : "SUPPLY";
  if (technical.zone_confirmed !== true || technical.zone_rejection !== true ||
      technical.zone_type !== zoneType) return null;
  const zoneLow = positive(technical.zone_low), zoneHigh = positive(technical.zone_high);
  const zoneDistance = Number(technical.zone_distance_atr);
  const pivotTime = technical.zone_pivot_open_time;
  if (zoneLow === null || zoneHigh === null || zoneLow >= zoneHigh ||
      !Number.isFinite(zoneDistance) || zoneDistance < 0 || zoneDistance > 1 ||
      !Number.isSafeInteger(pivotTime) || pivotTime <= 0 || pivotTime >= candleOpenTime) return null;
  const boundary = signal === "BULLISH" ? zoneHigh : zoneLow;
  if ((signal === "BULLISH" && signalPrice <= zoneHigh) ||
      (signal === "BEARISH" && signalPrice >= zoneLow)) return null;
  const measuredDistance = Math.abs(signalPrice - boundary) / atr;
  if (!Number.isFinite(measuredDistance) || measuredDistance > 1 ||
      Math.abs(measuredDistance - zoneDistance) > 0.15) return null;
  const volatilityPct = atr / price * 100;
  if (!Number.isFinite(volatilityPct) || volatilityPct > 2) return null;
  if (signal === "BULLISH" && !(signalPrice > sma10 && rsi > 50 && rsi < 70)) return null;
  if (signal === "BEARISH" && !(signalPrice < sma10 && rsi > 30 && rsi < 50)) return null;
  const trendStrength = Math.abs(sma10 - sma20) / price * 100;
  const momentumStrength = Math.abs(rsi - 50) / 18;
  const score = trendStrength * 10 + momentumStrength - volatilityPct * 0.5;
  if (!Number.isFinite(score)) return null;
  return { symbol, side: signal, price, risk_range: atr, signal_atr: atr, rsi,
    candle_open_time: candleOpenTime, zone_type: zoneType, zone_low: zoneLow,
    zone_high: zoneHigh, zone_distance_atr: measuredDistance,
    zone_pivot_open_time: pivotTime, volatility_pct: volatilityPct, score };
}

export function prepareLiveMarketSnapshot(technical, livePrice) {
  if (!technical || typeof technical !== "object" || Array.isArray(technical)) {
    throw new TypeError("technical snapshot must be an object");
  }
  const price = positive(livePrice);
  const signalPrice = positive(technical.signal_price ?? technical.price);
  if (price === null || signalPrice === null) throw new TypeError("invalid live market price");
  return { ...technical, signal_price: signalPrice, price,
    candle_open: price, candle_high: price, candle_low: price };
}
