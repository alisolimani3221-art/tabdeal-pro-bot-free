import test from "node:test";
import assert from "node:assert/strict";
import { createBtcCandleDurableObjectClass } from "../src/durable-object.js";

class FakeWebSocket {
  constructor() { this.listeners = {}; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  send() {}
  close() {}
}

class FakeSql {
  constructor() { this.paperPayload = null; }
  exec(query, ...args) {
    if (query.includes("INSERT INTO paper_engine_state")) {
      this.paperPayload = args[0];
      return { toArray: () => [] };
    }
    if (query.includes("SELECT payload FROM paper_engine_state")) {
      return { toArray: () => this.paperPayload ? [{ payload: this.paperPayload }] : [] };
    }
    return { toArray: () => [] };
  }
}

function makeContext(sql) {
  return { storage: {
    sql,
    get: async () => null,
    put: async () => {},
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
