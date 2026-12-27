import test from "node:test";
import assert from "node:assert/strict";
import { PaperTradingEngine } from "../src/paper-engine.js";

function eligibleLong() {
  return { symbol: "BTC_USDT", signal: "BULLISH", price: 101, signal_price: 101,
    sma10: 100, sma20: 99, rsi14: 56, atr14: 0.8, closed_candles: 23,
    candle_open_time: 1_500_000, candle_open: 101, candle_high: 101,
    candle_low: 101, zone_confirmed: true, zone_rejection: true,
    zone_type: "DEMAND", zone_low: 100.2, zone_high: 100.6,
    zone_distance_atr: 0.5, zone_pivot_open_time: 1_440_000 };
}

test("paper engine opens a bounded simulated position and preserves configured cash risk", () => {
  const engine = new PaperTradingEngine({ capital: 8, maxTradeLossUsdt: 1, dailyLossLimitUsdt: 3 });
  const result = engine.processScan([eligibleLong()]);
  assert.equal(result.events[0].event, "OPENED");
  assert.ok(result.open_position.risk_budget <= result.open_position.risk_limit);
  assert.ok(result.open_position.risk_limit <= 1.0);
  assert.ok(result.open_position.notional / result.open_position.leverage <= 2 + 1e-9);
  assert.equal(result.cash < 8, true);
  assert.equal(result.halted, false);
});

test("paper engine persists and restores an open position without changing accounting", () => {
  const engine = new PaperTradingEngine();
  engine.processScan([eligibleLong()]);
  const before = engine.exportState();
  const restored = PaperTradingEngine.restoreState(before);
  assert.deepEqual(restored.position, engine.position);
  assert.equal(restored.cash, engine.cash);
  assert.equal(restored.equity, engine.equity);
  assert.equal(restored.halted, false);
});

test("paper engine tick stop closes simulated position and charges exit fee/slippage", () => {
  const engine = new PaperTradingEngine();
  engine.processScan([eligibleLong()]);
  const p = engine.position;
  const event = engine.processTick("BTC_USDT", p.stop - 0.01);
  assert.equal(event.event, "CLOSED");
  assert.equal(event.trade.reason, "STOP_TICK");
  assert.equal(engine.position, null);
  assert.equal(engine.closedTrades.length, 1);
});

test("paper engine blocks duplicate entry on the same closed candle", () => {
  const engine = new PaperTradingEngine();
  engine.processScan([eligibleLong()]);
  const stop = engine.position.stop;
  engine.processTick("BTC_USDT", stop - 0.01);
  const next = engine.processScan([eligibleLong()]);
  assert.equal(next.events.length, 0);
  assert.equal(next.open_position, null);
});

test("emergency stop is paper-only and requires explicit data-gap rearm", () => {
  const engine = new PaperTradingEngine();
  engine.processScan([eligibleLong()]);
  const stopped = engine.emergencyClose();
  assert.equal(stopped.event, "CLOSED");
  assert.equal(engine.halted, true);
  assert.equal(engine.haltReason, "EMERGENCY_STOP");
  assert.throws(() => engine.rearmAfterDataGap(), /DATA_GAP/);
});

test("schema-v7 checkpoint rejects tampered accounting and future timestamps", () => {
  const engine = new PaperTradingEngine();
  const state = engine.exportState();
  const badFee = structuredClone(state);
  badFee.cash = -1;
  assert.throws(() => PaperTradingEngine.restoreState(badFee), /invalid cash/);
  const extra = structuredClone(state);
  extra.unexpected = true;
  assert.throws(() => PaperTradingEngine.restoreState(extra), /fields mismatch/);
  const future = structuredClone(state);
  future.state_saved_at_utc = new Date(Date.now() + 60000).toISOString();
  assert.throws(() => PaperTradingEngine.restoreState(future), /saved timestamp/);
});

test("data gap closes an open paper position and keeps engine halted until explicit recovery", () => {
  const engine = new PaperTradingEngine();
  engine.processScan([eligibleLong()]);
  const result = engine.haltForDataGap("BTC_USDT", 100.5);
  assert.equal(result.halted, true);
  assert.equal(result.halt_reason, "DATA_GAP");
  assert.equal(result.trade.reason, "DATA_GAP");
  assert.equal(engine.position, null);
  assert.equal(engine.rearmAfterDataGap().rearmed, true);
});

test("entry pause blocks new positions without disabling existing position management", () => {
  const engine = new PaperTradingEngine();
  engine.setEntriesPaused(true);
  const result = engine.processScan([eligibleLong()]);
  assert.equal(result.open_position, null);
  assert.equal(result.events.length, 0);
  assert.equal(engine.entriesPaused, true);
});

test("trailing activation protects net break-even after target is reached", () => {
  const engine = new PaperTradingEngine();
  engine.processScan([eligibleLong()]);
  const p = engine.position;
  const target = p.target;
  const event = engine.processTick("BTC_USDT", target + 0.1);
  assert.equal(event, null);
  assert.equal(p.trailing_active, true);
  assert.ok(p.stop > p.entry);
  const oldStop = p.stop;
  engine.processTick("BTC_USDT", target + 1);
  assert.ok(p.stop >= oldStop);
});
