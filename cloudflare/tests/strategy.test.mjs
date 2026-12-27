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
