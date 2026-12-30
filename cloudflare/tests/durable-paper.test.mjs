import test from "node:test";
import assert from "node:assert/strict";
import { createBtcCandleDurableObjectClass } from "../src/durable-object.js";
import { PaperTradingEngine } from "../src/paper-engine.js";

class FakeWebSocket {
  constructor() { this.listeners = {}; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  send() {}
  close() {}
}

class FakeSql {
  constructor() { this.paperPayload = null; this.failWrite = false; this.closedRows = []; }
  exec(query, ...args) {
    if (query.includes("INSERT INTO paper_engine_state")) {
      if (this.failWrite) throw new Error("simulated SQLite write failure");
      this.paperPayload = args[0];
      return { toArray: () => [] };
    }
    if (query.includes("SELECT payload FROM paper_engine_state")) {
      return { toArray: () => this.paperPayload ? [{ payload: this.paperPayload }] : [] };
    }
    if (query.includes("SELECT open_time_ms FROM candles ORDER BY open_time_ms DESC LIMIT 1")) {
      return { toArray: () => this.closedRows.length ? [this.closedRows[this.closedRows.length-1]] : [] };
    }
    if (query.includes("FROM candles ORDER BY open_time_ms DESC LIMIT")) {
      return { toArray: () => [...this.closedRows] };
    }
    return { toArray: () => [] };
  }
}

function makeContext(sql, savedCurrent = null, kv = new Map()) {
  return { storage: {
    sql,
    get: async (key) => key === "current_candle" ? savedCurrent : (kv.get(key) ?? null),
    put: async (key, value) => { kv.set(key, value); },
    setAlarm: async () => {},
  }};
}

test("Durable Object creates and restores a persistent paper-only engine", async () => {
  const prior = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
  try {
    const Base = class {};
    const DO = createBtcCandleDurableObjectClass(Base);
    const sql = new FakeSql();
    const first = new DO(makeContext(sql), {});
    const firstResponse = await first.fetch(new Request("https://do.internal/paper/state"));
    const firstState = await firstResponse.json();
    assert.equal(firstState.available, true);
    assert.equal(firstState.paper_only, true);
    assert.equal(firstState.live_orders_enabled, false);
    assert.equal(firstState.cash_usdt, 8);
    assert.equal(firstState.max_trade_loss_usdt, 1);
    assert.equal(firstState.daily_loss_limit_usdt, 3);
    assert.ok(sql.paperPayload);

    const second = new DO(makeContext(sql), {});
    const secondResponse = await second.fetch(new Request("https://do.internal/paper/state"));
    const secondState = await secondResponse.json();
    assert.equal(secondState.available, true);
    assert.equal(secondState.cash_usdt, 8);
    assert.equal(secondState.halted, false);
    assert.equal(secondState.closed_trades, 0);
  } finally {
    if (prior === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = prior;
  }
});

test("Durable Object fails closed instead of resetting a corrupted paper checkpoint", async () => {
  const prior = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
  try {
    const Base = class {};
    const DO = createBtcCandleDurableObjectClass(Base);
    const sql = new FakeSql();
    sql.paperPayload = JSON.stringify({ schema_version: 7, cash: -1 });
    const instance = new DO(makeContext(sql), {});
    const response = await instance.fetch(new Request("https://do.internal/paper/state"));
    const state = await response.json();
    assert.equal(state.available, false);
    assert.equal(state.halted, true);
    assert.equal(state.restore_error, "paper_state_restore_failed");
    assert.equal(sql.paperPayload, JSON.stringify({ schema_version: 7, cash: -1 }));
  } finally {
    if (prior === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = prior;
  }
});

test("restored open paper position is flattened and halted on reconnect data gap", async () => {
  const prior = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
  try {
    const engine = new PaperTradingEngine();
    const candidate = { symbol:"BTC_USDT", signal:"BULLISH", price:101, signal_price:101,
      sma10:100, sma20:99, rsi14:56, atr14:0.8, closed_candles:23,
      candle_open_time:1_500_000, zone_confirmed:true, zone_rejection:true,
      zone_type:"DEMAND", zone_low:100.2, zone_high:100.6,
      zone_distance_atr:0.5, zone_pivot_open_time:1_440_000 };
    const opened = engine.processScan([candidate]);
    assert.equal(opened.events[0].event,"OPENED");
    const sql = new FakeSql();
    sql.paperPayload = JSON.stringify(engine.exportState());
    const current = { open_time_ms:1_500_000, open:101, high:101, low:101, close:101,
      volume:1, first_trade_time_ms:1_500_001, last_trade_time_ms:1_500_002,
      source_session:"old", partial:false, sequences:[] };
    const DO = createBtcCandleDurableObjectClass(class {});
    const instance = new DO(makeContext(sql,current), {});
    await instance.restorePromise;
    await instance.processPaperTrade({price:100.5,timestamp_ms:1_500_003},{gapDetected:true,riskGapDetected:true});
    const status = instance.paperHealth();
    assert.equal(status.halted,true);
    assert.equal(status.halt_reason,"DATA_GAP");
    assert.equal(status.open_position,null);
    assert.equal(status.closed_trades,1);
    assert.equal(status.live_orders_enabled,false);
  } finally {
    if (prior === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = prior;
  }
});

test("paper engine disables itself if durable checkpoint writes fail", async () => {
  const prior = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
  try {
    const DO = createBtcCandleDurableObjectClass(class {});
    const sql = new FakeSql();
    const kv = new Map();
    const instance = new DO(makeContext(sql,null,kv), {});
    await instance.restorePromise;
    sql.failWrite = true;
    await instance.processPaperTrade({price:100,timestamp_ms:Date.now()},{});
    await Promise.resolve();
    assert.equal(instance.paperEngine,null);
    assert.equal(instance.paperRestoreError,"paper_state_persist_failed");
    assert.equal(instance.paperHealth().available,false);
    assert.equal(instance.paperHealth().halted,true);
    const restarted = new DO(makeContext(sql,null,kv), {});
    await restarted.restorePromise;
    assert.equal(restarted.paperEngine,null);
    assert.equal(restarted.paperRestoreError,"paper_state_persist_failed");
  } finally {
    if (prior === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = prior;
  }
});

test("DATA_GAP halt rearms only after the latest 23 server candles are contiguous and fresh", async () => {
  const engine = new PaperTradingEngine();
  const candidate = { symbol:"BTC_USDT", signal:"BULLISH", price:101, signal_price:101,
    sma10:100, sma20:99, rsi14:56, atr14:0.8, closed_candles:23,
    candle_open_time:1_500_000, zone_confirmed:true, zone_rejection:true,
    zone_type:"DEMAND", zone_low:100.2, zone_high:100.6,
    zone_distance_atr:0.5, zone_pivot_open_time:1_440_000 };
  engine.processScan([candidate]);
  engine.haltForDataGap("BTC_USDT",100.5);
  const sql = new FakeSql();
  sql.paperPayload = JSON.stringify(engine.exportState());
  const DO = createBtcCandleDurableObjectClass(class {});
  const instance = new DO(makeContext(sql), {});
  await instance.restorePromise;
  const start = 1_798_270_200_000;
  const candles = Array.from({length:23},(_,i)=>({
    open_time_ms:start+i*60_000,open:100,high:101,low:99,close:100,volume:1
  }));
  const formingOpen = start+23*60_000, first = formingOpen+1000, last = formingOpen+2000;
  instance.paperSnapshot = () => ({symbol:"BTC_USDT",interval:"1m",candles,
    contiguous_closed_candles:23,forming_candle:{open_time_ms:formingOpen,open:100,
      high:101,low:99,close:100,volume:1,first_trade_time_ms:first,
      last_trade_time_ms:last,partial:false},
    last_trade_time_ms:last,server_time_ms:last+1000,upstream_connected:true});
  instance.lastPaperScanMonotonicMs = performance.now();
  await instance.processPaperTrade({price:100.25,timestamp_ms:last+500},{});
  assert.equal(instance.paperEngine.halted,false);
  assert.equal(instance.paperEngine.haltReason,null);
});

test("bounded reconnect gap keeps an open paper position under normal tick protection", async () => {
  const engine = new PaperTradingEngine();
  const candidate = { symbol:"BTC_USDT", signal:"BULLISH", price:101, signal_price:101,
    sma10:100, sma20:99, rsi14:56, atr14:0.8, closed_candles:23,
    candle_open_time:1_500_000, zone_confirmed:true, zone_rejection:true,
    zone_type:"DEMAND", zone_low:100.2, zone_high:100.6,
    zone_distance_atr:0.5, zone_pivot_open_time:1_440_000 };
  engine.processScan([candidate]);
  const sql = new FakeSql();
  sql.paperPayload = JSON.stringify(engine.exportState());
  const DO = createBtcCandleDurableObjectClass(class {});
  const instance = new DO(makeContext(sql), {});
  await instance.restorePromise;
  instance.paperPersistedRecoveryPending = false;
  instance.lastPaperScanMonotonicMs = performance.now();
  await instance.processPaperTrade({price:100.5,timestamp_ms:Date.now()},{gapDetected:true,riskGapDetected:false});
  assert.equal(instance.paperEngine.halted,false);
  assert.notEqual(instance.paperEngine.position,null);
  assert.equal(instance.paperEngine.position.last_price,100.5);
});

test("restored position older than five minutes is flattened at the first fresh server trade", async () => {
  const engine = new PaperTradingEngine();
  const candidate = { symbol:"BTC_USDT", signal:"BULLISH", price:101, signal_price:101,
    sma10:100, sma20:99, rsi14:56, atr14:0.8, closed_candles:23,
    candle_open_time:1_500_000, zone_confirmed:true, zone_rejection:true,
    zone_type:"DEMAND", zone_low:100.2, zone_high:100.6,
    zone_distance_atr:0.5, zone_pivot_open_time:1_440_000 };
  engine.processScan([candidate]);
  engine.stateSavedAtUtc = new Date(Date.now()-301_000).toISOString();
  const sql = new FakeSql();
  sql.paperPayload = JSON.stringify(engine.exportState());
  const now = Date.now(), bucket = Math.floor(now/60_000)*60_000;
  const current = {open_time_ms:bucket,open:101,high:101,low:101,close:101,
    volume:1,first_trade_time_ms:bucket+1000,last_trade_time_ms:bucket+2000,
    partial:false,event_signatures:[],source_session:"old"};
  const DO = createBtcCandleDurableObjectClass(class {});
  const instance = new DO(makeContext(sql,current), {});
  await instance.restorePromise;
  const tradeTime = bucket+3000;
  const raw = JSON.stringify({trade:{symbol:"BTC_USDT",price:100.5,quantity:1,
    timestamp:tradeTime,sequence:987}});
  await instance.onMessage(raw,tradeTime+1000);
  assert.equal(instance.paperEngine.halted,true);
  assert.equal(instance.paperEngine.haltReason,"DATA_GAP");
  assert.equal(instance.paperEngine.position,null);
  assert.equal(instance.paperEngine.closedTrades.length,1);
});

test("reconnect policy preserves a position for one or two missing minutes but flattens after three", async () => {
  const prior = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
  try {
    async function run(missingMinutes) {
      const engine = new PaperTradingEngine();
      const candidate = { symbol:"BTC_USDT", signal:"BULLISH", price:101, signal_price:101,
        sma10:100, sma20:99, rsi14:56, atr14:0.8, closed_candles:23,
        candle_open_time:1_500_000, zone_confirmed:true, zone_rejection:true,
        zone_type:"DEMAND", zone_low:100.2, zone_high:100.6,
        zone_distance_atr:0.5, zone_pivot_open_time:1_440_000 };
      engine.processScan([candidate]);
      const sql = new FakeSql();
      sql.paperPayload = JSON.stringify(engine.exportState());
      const now = Date.now(), bucket = Math.floor(now/60_000)*60_000;
      sql.closedRows = [{open_time_ms:bucket-(missingMinutes+1)*60_000,open:100,high:101,
        low:99,close:100,volume:1,first_trade_time_ms:bucket-1000,
        last_trade_time_ms:bucket-500,source_session:"old",status:"complete"}];
      const DO = createBtcCandleDurableObjectClass(class {});
      const instance = new DO(makeContext(sql), {});
      await instance.restorePromise;
      instance.lastPaperScanMonotonicMs = performance.now();
      const tradeTime = bucket+1000;
      const raw = JSON.stringify({trade:{symbol:"BTC_USDT",price:100.5,quantity:1,
        timestamp:tradeTime,sequence:500+missingMinutes}});
      await instance.onMessage(raw,tradeTime+1000);
      return instance.paperHealth();
    }
    const shortGap = await run(1);
    assert.equal(shortGap.halted,false);
    assert.notEqual(shortGap.open_position,null);
    assert.equal(shortGap.open_position.last_price,100.5);
    const boundaryGap = await run(2);
    assert.equal(boundaryGap.halted,false);
    assert.notEqual(boundaryGap.open_position,null);
    const longGap = await run(3);
    assert.equal(longGap.halted,true);
    assert.equal(longGap.halt_reason,"DATA_GAP");
    assert.equal(longGap.open_position,null);
    assert.equal(longGap.closed_trades,1);
  } finally {
    if (prior === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = prior;
  }
});

test("daily paper loss lock resets only after UTC day rollover and fresh server history", async () => {
  const engine = new PaperTradingEngine();
  engine.dailyLossDate = new Date(Date.now()-86_400_000).toISOString().slice(0,10);
  engine.halted = true;
  engine.haltReason = "DAILY_MAX_LOSS";
  engine.haltDetail = "fixed UTC daily paper loss limit reached";
  const sql = new FakeSql();
  sql.paperPayload = JSON.stringify(engine.exportState());
  const DO = createBtcCandleDurableObjectClass(class {});
  const instance = new DO(makeContext(sql), {});
  await instance.restorePromise;
  const start = 1_798_270_200_000;
  const candles = Array.from({length:23},(_,i)=>({
    open_time_ms:start+i*60_000,open:100,high:101,low:99,close:100,volume:1
  }));
  const formingOpen = start+23*60_000, first = formingOpen+1000, last = formingOpen+2000;
  instance.paperSnapshot = () => ({symbol:"BTC_USDT",interval:"1m",candles,
    contiguous_closed_candles:23,forming_candle:{open_time_ms:formingOpen,open:100,
      high:101,low:99,close:100,volume:1,first_trade_time_ms:first,
      last_trade_time_ms:last,partial:true},
    last_trade_time_ms:last,server_time_ms:last+1000,upstream_connected:true,
    reconnect_check_pending:false});
  instance.lastPaperScanMonotonicMs = performance.now();
  await instance.processPaperTrade({price:100.25,timestamp_ms:last+500},{});
  assert.equal(instance.paperEngine.halted,false);
  assert.equal(instance.paperEngine.dailyLossDate,new Date().toISOString().slice(0,10));
  assert.equal(instance.paperEngine.dailyStartEquity,8);
});

test("same-minute reconnect with no missed closed minute preserves the position", async () => {
  const engine = new PaperTradingEngine();
  const candidate = { symbol:"BTC_USDT", signal:"BULLISH", price:101, signal_price:101,
    sma10:100, sma20:99, rsi14:56, atr14:0.8, closed_candles:23,
    candle_open_time:1_500_000, zone_confirmed:true, zone_rejection:true,
    zone_type:"DEMAND", zone_low:100.2, zone_high:100.6,
    zone_distance_atr:0.5, zone_pivot_open_time:1_440_000 };
  engine.processScan([candidate]);
  const sql = new FakeSql();
  sql.paperPayload = JSON.stringify(engine.exportState());
  const now = Date.now(), bucket = Math.floor(now/60_000)*60_000;
  sql.closedRows = [{open_time_ms:bucket-60_000,open:100,high:101,low:99,
    close:100,volume:1,first_trade_time_ms:bucket-59_000,
    last_trade_time_ms:bucket-1000,source_session:"old",status:"complete"}];
  const current = {open_time_ms:bucket,open:101,high:101,low:101,close:101,
    volume:1,first_trade_time_ms:bucket+500,last_trade_time_ms:bucket+1000,
    partial:false,event_signatures:[],source_session:"old"};
  const DO = createBtcCandleDurableObjectClass(class {});
  const instance = new DO(makeContext(sql,current), {});
  await instance.restorePromise;
  instance.lastPaperScanMonotonicMs = performance.now();
  const tradeTime = bucket+2000;
  const raw = JSON.stringify({trade:{symbol:"BTC_USDT",price:100.75,quantity:1,
    timestamp:tradeTime,sequence:901}});
  await instance.onMessage(raw,tradeTime+1000);
  assert.equal(instance.paperEngine.halted,false);
  assert.notEqual(instance.paperEngine.position,null);
  assert.equal(instance.paperEngine.position.last_price,100.75);
});
