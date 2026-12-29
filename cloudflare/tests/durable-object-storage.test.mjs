import test from "node:test";
import assert from "node:assert/strict";
import { createBtcCandleDurableObjectClass } from "../src/durable-object.js";

function makeDurableObject() {
  const puts = [];
  const sqlWrites = [];
  const sql = {
    exec(statement) {
      if (/^SELECT/.test(statement.trim())) return { toArray: () => [] };
      sqlWrites.push(statement);
      return { toArray: () => [] };
    },
  };
  const ctx = {
    storage: {
      sql,
      get: async () => undefined,
      put: async (key, value) => { puts.push({ key, value }); },
      setAlarm: async () => {},
    },
  };
  const DurableObject = createBtcCandleDurableObjectClass(class {});
  const instance = new DurableObject(ctx, {});
  return { instance, puts, sqlWrites };
}

test("forming candle durable checkpoints are throttled to one write per interval", async () => {
  const { instance, puts } = makeDurableObject();
  await instance.restorePromise;
  instance.current = {
    open_time_ms: 60_000, open: 100, high: 101, low: 99, close: 100,
    volume: 1, first_trade_time_ms: 60_001, last_trade_time_ms: 60_002,
    partial: false, sequences: [],
  };
  const before = puts.filter(item => item.key === "current_candle").length;
  await instance.persistCurrentCandle();
  await instance.persistCurrentCandle();
  const after = puts.filter(item => item.key === "current_candle").length;
  assert.equal(after - before, 1);
  await instance.persistCurrentCandle({ force: true });
  assert.equal(puts.filter(item => item.key === "current_candle").length - before, 2);
});

test("paper engine SQL checkpoints are throttled but forceable", async () => {
  const { instance, sqlWrites } = makeDurableObject();
  await instance.restorePromise;
  const before = sqlWrites.filter(sql => sql.startsWith("INSERT INTO paper_engine_state")).length;
  await instance.persistPaperStateOrDisable();
  await instance.persistPaperStateOrDisable();
  let after = sqlWrites.filter(sql => sql.startsWith("INSERT INTO paper_engine_state")).length;
  assert.equal(after - before, 1);
  await instance.persistPaperStateOrDisable({ force: true });
  after = sqlWrites.filter(sql => sql.startsWith("INSERT INTO paper_engine_state")).length;
  assert.equal(after - before, 2);
});
