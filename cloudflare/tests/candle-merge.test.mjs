import test from "node:test";
import assert from "node:assert/strict";
import { mergeCandleSets } from "../src/candle-merge.js";

function candle(open_time_ms, overrides = {}) {
  return {
    open_time_ms, open: 100, high: 105, low: 98, close: 103, volume: 2,
    first_trade_time_ms: open_time_ms + 1_000,
    last_trade_time_ms: open_time_ms + 58_000,
    status: "complete", source_session: "session-a", ...overrides
  };
}

test("backup fills a minute absent from primary without adding volumes", () => {
  const t = 1_800_000_000_000;
  const result = mergeCandleSets(
    [candle(t), candle(t + 120_000)],
    [candle(t + 60_000, { volume: 3, source_session: "session-b" })]
  );
  assert.equal(result.candles.length, 3);
  assert.deepEqual(result.candles.map((row) => row.selected_source), ["primary", "backup", "primary"]);
  assert.equal(result.candles[1].volume, 3);
  assert.equal(result.contiguous_closed_candles, 3);
});

test("matching copies are corroborated and volume is not doubled", () => {
  const t = 1_800_000_000_000;
  const row = candle(t);
  const result = mergeCandleSets([row], [{ ...row, source_session: "session-b" }]);
  assert.equal(result.candles.length, 1);
  assert.equal(result.candles[0].volume, 2);
  assert.equal(result.candles[0].selected_source, "corroborated");
});

test("conflicting copies are quarantined and break readiness continuity", () => {
  const t = 1_800_000_000_000;
  const result = mergeCandleSets(
    [candle(t), candle(t + 60_000), candle(t + 120_000)],
    [candle(t, { close: 104 })]
  );
  assert.equal(result.conflicts.length, 1);
  assert.equal(result.conflicts[0].reason, "source_candle_conflict");
  assert.deepEqual(result.candles.map((row) => row.open_time_ms), [t + 60_000, t + 120_000]);
  assert.equal(result.contiguous_closed_candles, 2);
});

test("partial and malformed candles are rejected", () => {
  const t = 1_800_000_000_000;
  const result = mergeCandleSets(
    [candle(t, { status: "partial" }), candle(t + 60_000, { volume: 0 }), candle(t + 120_000 + 1, {})],
    [null, candle(t + 180_000)]
  );
  assert.equal(result.rejected.primary, 3);
  assert.equal(result.rejected.backup, 1);
  assert.equal(result.candles.length, 1);
  assert.equal(result.contiguous_closed_candles, 1);
});

test("event-time disagreement is quarantined exactly, not hidden by price tolerance", () => {
  const t = 1_800_000_000_000;
  const result = mergeCandleSets(
    [candle(t)],
    [candle(t, { first_trade_time_ms: t + 1_001 })]
  );
  assert.equal(result.candles.length, 0);
  assert.equal(result.conflicts.length, 1);
});

test("conflicting duplicate rows from one source are never resolved by arrival order", () => {
  const t = 1_800_000_000_000;
  const result = mergeCandleSets(
    [candle(t), candle(t, { close: 104, last_trade_time_ms: t + 59_000 })],
    []
  );
  assert.equal(result.candles.length, 0);
  assert.deepEqual(result.conflicts, [{
    open_time_ms: t,
    reason: "source_internal_conflict_without_clean_backup"
  }]);
});

test("a clean independent source can fail over when the other source has conflicting duplicate rows", () => {
  const t = 1_800_000_000_000;
  const cleanBackup = candle(t, { volume: 4, source_session: "session-b" });
  const result = mergeCandleSets(
    [candle(t), candle(t, { close: 104 })],
    [cleanBackup]
  );
  assert.equal(result.candles.length, 1);
  assert.equal(result.candles[0].selected_source, "backup");
  assert.equal(result.candles[0].volume, 4);
  assert.deepEqual(result.source_conflicts, [{
    open_time_ms: t, source: "primary", reason: "duplicate_rows_disagree"
  }]);
  assert.equal(result.conflicts.length, 0);
});

test("identical duplicate rows from one source are harmlessly collapsed", () => {
  const t = 1_800_000_000_000;
  const row = candle(t);
  const result = mergeCandleSets([row, { ...row }], []);
  assert.equal(result.candles.length, 1);
  assert.equal(result.source_conflicts.length, 0);
});
