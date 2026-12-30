import test from "node:test";
import assert from "node:assert/strict";
import { analyzeKlines, analyzeLiveOneMinute } from "../src/strategy.js";

function flatCandles(count = 25) {
  return Array.from({ length: count }, (_, i) => ({
    open_time_ms: i * 60_000, open: 100, high: 101, low: 99,
    close: 100, volume: 1,
  }));
}

test("1m analyzer excludes the forming candle and calculates neutral flat market", () => {
  const rows = flatCandles();
  rows.at(-1).close = 500; // forming price must not contaminate indicators
  const result = analyzeLiveOneMinute(rows);
  assert.equal(result.closed_candles, 23);
  assert.equal(result.price, 100);
  assert.equal(result.sma10, 100);
  assert.equal(result.sma20, 100);
  assert.equal(result.rsi14, 50);
  assert.equal(result.signal, "NEUTRAL");
  assert.equal(result.zone_confirmed, false);
});

test("1m analyzer rejects a gap inside the active 23-candle window", () => {
  const rows = flatCandles();
  rows[10].open_time_ms += 60_000;
  assert.throws(() => analyzeLiveOneMinute(rows), /strictly increasing|spacing|gap-free/);
});

test("1m analyzer supports normalized object rows and numeric arrays", () => {
  const objects = flatCandles();
  const arrays = objects.map(c => [c.open_time_ms, c.open, c.high, c.low, c.close, c.volume]);
  assert.deepEqual(analyzeLiveOneMinute(objects), analyzeLiveOneMinute(arrays));
});

test("generic analyzer rejects non-finite and malformed OHLC rows", () => {
  const rows = flatCandles();
  rows[3].high = Number.NaN;
  assert.throws(() => analyzeKlines(rows), /finite/);
  const bad = flatCandles();
  bad[3].low = 102;
  assert.throws(() => analyzeKlines(bad), /inconsistent/);
});


import { rankSignal, prepareLiveMarketSnapshot } from "../src/strategy.js";

function eligibleLong() {
  return { symbol: "BTC_USDT", signal: "BULLISH", price: 101, signal_price: 101,
    sma10: 100, sma20: 99, rsi14: 56, atr14: 0.8, closed_candles: 23,
    candle_open_time: 1_500_000, zone_confirmed: true, zone_rejection: true,
    zone_type: "DEMAND", zone_low: 100.2, zone_high: 100.6,
    zone_distance_atr: 0.5, zone_pivot_open_time: 1_440_000 };
}

test("paper entry gate accepts only a fully confirmed 1m demand retest", () => {
  const ranked = rankSignal(eligibleLong());
  assert.equal(ranked.side, "BULLISH");
  assert.equal(ranked.symbol, "BTC_USDT");
  assert.equal(ranked.risk_range, 0.8);
  assert.ok(Number.isFinite(ranked.score));
});

test("paper entry gate fails closed for missing zone rejection or wrong SMA order", () => {
  const noRejection = eligibleLong();
  noRejection.zone_rejection = false;
  assert.equal(rankSignal(noRejection), null);
  const counterTrend = eligibleLong();
  counterTrend.sma10 = 98;
  assert.equal(rankSignal(counterTrend), null);
});

test("live mark does not overwrite the closed-candle signal price", () => {
  const snapshot = prepareLiveMarketSnapshot(eligibleLong(), 102.5);
  assert.equal(snapshot.signal_price, 101);
  assert.equal(snapshot.price, 102.5);
  assert.equal(snapshot.candle_high, 102.5);
});
