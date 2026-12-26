import test from 'node:test';
import assert from 'node:assert/strict';
import { createBtcCandleDurableObjectClass } from '../src/durable-object.js';
class TestDurableObjectBase { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }
const BtcCandleDurableObject = createBtcCandleDurableObjectClass(TestDurableObjectBase);

function makeContext() {
  const saved = new Map();
  const inserted = [];
  const alarms = [];
  const ctx = {
    storage: {
      sql: {
        exec(query, ...args) {
          if (query.startsWith('INSERT OR REPLACE INTO candles')) inserted.push(args);
          return { toArray: () => [] };
        }
      },
      async get(key) { return saved.get(key); },
      async put(key, value) { saved.set(key, structuredClone(value)); },
      setAlarm(timestamp) { alarms.push(timestamp); }
    }
  };
  return { ctx, inserted, alarms };
}
const trade = (timestamp, price) => JSON.stringify({
  trade: { symbol: 'BTC_USDT', price, amount: '0.01', updated: timestamp }
});


test('invalid message counters are persisted immediately and restored after reconstruction', async () => {
  const { ctx } = makeContext();
  const first = new BtcCandleDurableObject(ctx, {});
  await first.restorePromise;
  first.sessionId = 'session-test';
  await first.onMessage(JSON.stringify({ trade: { symbol: 'BTC_USDT', price: 0, amount: '0.01', updated: '2026-12-25T10:00:00Z' } }), Date.now());
  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  const health = restored.health();
  assert.equal(health.socket_diagnostics.invalid_message_count, 1);
  assert.equal(health.socket_diagnostics.last_invalid_message_reason, 'invalid_price_or_quantity');
  assert.equal(health.socket_diagnostics.trade_validation_rejection_count, 1);
  assert.equal(health.socket_diagnostics.last_trade_validation_rejection_reason, 'invalid_price_or_quantity');
  assert.ok(Number.isSafeInteger(health.socket_diagnostics.diagnostics_persisted_at_ms));
});

test('non-trade websocket frames do not increment trade validation rejections', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  await object.onMessage(JSON.stringify({ event: 'heartbeat' }), Date.now());
  const health = object.health();
  assert.equal(health.socket_diagnostics.invalid_message_count, 1);
  assert.equal(health.socket_diagnostics.last_invalid_message_reason, 'missing_trade_object');
  assert.equal(health.socket_diagnostics.trade_validation_rejection_count, 0);
  assert.equal(health.socket_diagnostics.last_trade_validation_rejection_reason, null);
});

test('message counter snapshots persist on a bounded ten-second cadence', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const oldSnapshot = Date.now() - 11_000;
  object.diagnostics.diagnostics_persisted_at_ms = oldSnapshot;
  await object.saveDiagnostics({ diagnostics_persisted_at_ms: oldSnapshot });
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.sessionId = 'session-cadence';
  object.connectionOpenedAtMs = Date.now() - 60_000;
  object.queueSocketMessage(socket, trade(Date.now(), '90000'));
  await object.messageQueue;
  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  assert.equal(restored.diagnostics.message_count, 1);
  assert.ok(restored.diagnostics.diagnostics_persisted_at_ms >= oldSnapshot + 10_000);
});

test('reconnect mid-minute cannot certify that partial minute, but next fully observed minute can', async () => {
  const { ctx, inserted } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const minute = 1_800_000_000_000;
  object.connectionOpenedAtMs = minute + 20_000;
  await object.onMessage(trade(minute + 30_000, '90000'), minute + 30_000);
  assert.equal(object.current.partial, true);

  // Simulate a disconnect and a reconnect after the next minute has already begun.
  object.connectionOpenedAtMs = minute + 60_000 + 5_000;
  await object.onMessage(trade(minute + 60_000 + 10_000, '90010'), minute + 60_000 + 10_000);
  assert.equal(object.current.partial, true);

  await object.onMessage(trade(minute + 120_000 + 10_000, '90020'), minute + 120_000 + 10_000);
  assert.equal(object.current.partial, false);

  await object.onMessage(trade(minute + 180_000 + 10_000, '90030'), minute + 180_000 + 10_000);
  assert.equal(inserted.length, 1);
  assert.equal(inserted[0][0], minute + 120_000);
});


test('late valid trade corrects an existing completed prior-minute candle without moving freshness backward', async () => {
  const { ctx } = makeContext();
  const minute = 1_800_000_000_000;
  const stored = {
    open_time_ms: minute, open: 100, high: 105, low: 99, close: 104, volume: 2,
    first_trade_time_ms: minute + 1_000, last_trade_time_ms: minute + 50_000,
    source_session: 'session-old'
  };
  let updateArgs = null;
  ctx.storage.sql.exec = (query, ...args) => {
    if (query.startsWith('SELECT open_time_ms')) return { toArray: () => [{ ...stored }] };
    if (query.startsWith('UPDATE candles SET')) { updateArgs = args; return { toArray: () => [] }; }
    return { toArray: () => [] };
  };
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  object.current = {
    open_time_ms: minute + 60_000, open: 110, high: 110, low: 110, close: 110, volume: 1,
    first_trade_time_ms: minute + 61_000, last_trade_time_ms: minute + 61_000,
    partial: false, sequences: [], source_session: 'session-new'
  };
  object.lastAcceptedTradeMs = minute + 61_000;
  const lateTimestamp = minute + 55_000;
  await object.onMessage(trade(lateTimestamp, '107'), lateTimestamp + 1_000);

  assert.ok(updateArgs);
  assert.equal(updateArgs[0], 100); // open is unchanged
  assert.equal(updateArgs[1], 107); // high
  assert.equal(updateArgs[2], 99);  // low
  assert.equal(updateArgs[3], 107); // close
  assert.equal(updateArgs[4], 2.01); // volume
  assert.equal(updateArgs[5], minute + 1_000);
  assert.equal(updateArgs[6], lateTimestamp);
  assert.equal(updateArgs[7], minute);
  assert.equal(object.lastAcceptedTradeMs, minute + 61_000);
});


test('late trade never creates a missing prior-minute candle', async () => {
  const { ctx, inserted } = makeContext();
  const minute = 1_800_000_000_000;
  let updates = 0;
  ctx.storage.sql.exec = (query) => {
    if (query.startsWith('SELECT open_time_ms')) return { toArray: () => [] };
    if (query.startsWith('UPDATE candles SET')) updates += 1;
    return { toArray: () => [] };
  };
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  object.current = {
    open_time_ms: minute + 60_000, open: 110, high: 110, low: 110, close: 110, volume: 1,
    first_trade_time_ms: minute + 61_000, last_trade_time_ms: minute + 61_000,
    partial: false, sequences: [], source_session: 'session-new'
  };
  const before = structuredClone(object.current);
  const lateTimestamp = minute + 55_000;
  await object.onMessage(trade(lateTimestamp, '107'), lateTimestamp + 1_000);

  assert.equal(updates, 0);
  assert.equal(inserted.length, 0);
  assert.deepEqual(object.current, before);
});

test('late close from a replaced socket cannot mark the active socket disconnected', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const oldSocket = {};
  const activeSocket = {};
  object.socket = activeSocket;
  object.connected = true;
  object.connecting = false;
  object.failures = 0;

  object.handleSocketClose(oldSocket);

  assert.equal(object.socket, activeSocket);
  assert.equal(object.connected, true);
  assert.equal(object.connecting, false);
  assert.equal(object.failures, 0);
});

test('queued messages from a superseded socket are discarded when processed', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const oldSocket = {};
  const activeSocket = {};
  object.socket = activeSocket;
  let processed = 0;
  object.onMessage = async () => { processed += 1; };
  object.queueSocketMessage(oldSocket, trade(1_800_000_000_000, '90000'));
  await object.messageQueue;
  assert.equal(processed, 0);
});

test('readiness requires 23 contiguous closed candles, a live socket, and a fresh trade', async () => {
  const { ctx } = makeContext();
  const now = Date.now();
  const rows = Array.from({ length: 23 }, (_, i) => ({ open_time_ms: now - (22 - i) * 60_000 }));
  ctx.storage.sql.exec = () => ({ toArray: () => rows.slice().reverse() });
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  object.connected = true;
  object.current = { partial: false };
  object.lastAcceptedTradeMs = now;
  assert.equal(object.readiness().ready, true);

  object.lastAcceptedTradeMs = now - 31_000;
  assert.equal(object.readiness().ready, false);
  object.lastAcceptedTradeMs = now;
  object.connected = false;
  assert.equal(object.readiness().ready, false);
});

test('readiness rejects a 23-row history containing a minute gap', async () => {
  const { ctx } = makeContext();
  const now = Date.now();
  const rows = Array.from({ length: 23 }, (_, i) => ({ open_time_ms: now - (22 - i) * 60_000 }));
  for (let i = 8; i < rows.length; i++) rows[i] = { open_time_ms: rows[i].open_time_ms + 60_000 };
  ctx.storage.sql.exec = () => ({ toArray: () => rows.slice().reverse() });
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  object.connected = true;
  object.current = { partial: false };
  object.lastAcceptedTradeMs = now;
  assert.equal(object.readiness().ready, false);
  assert.equal(object.readiness().contiguous_closed_candles, 15);
});


test('first public read starts the upstream WebSocket without waiting for Cron', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  let constructed = 0;
  globalThis.WebSocket = class {
    constructor(url) { this.url = url; constructed += 1; }
    addEventListener() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    const response = await object.fetch(new Request('https://do.internal/health'));
    assert.equal(response.status, 200);
    assert.equal(constructed, 1);
    assert.equal(object.connecting, true);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('completed candle keeps the WebSocket session that produced its trades', async () => {
  const { ctx, inserted } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const minute = 1_800_000_000_000;
  object.sessionId = 'session-B';
  object.connectionOpenedAtMs = minute;
  object.current = {
    open_time_ms: minute, open: 100, high: 105, low: 99, close: 104, volume: 2,
    first_trade_time_ms: minute + 1_000, last_trade_time_ms: minute + 59_000,
    partial: false, sequences: [], source_session: 'session-A'
  };

  await object.onMessage(trade(minute + 60_000 + 1_000, '106'), minute + 60_000 + 1_000);

  assert.equal(inserted.length, 1);
  assert.equal(inserted[0][8], 'session-A');
  assert.equal(object.current.source_session, 'session-B');
});


test('keepalive alarm preserves a fresh upstream socket and schedules the next wake', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  let closeCalls = 0;
  const activeSocket = { close() { closeCalls += 1; } };
  object.socket = activeSocket;
  object.connected = true;
  object.connecting = false;
  object.lastAcceptedTradeMs = Date.now();

  await object.alarm();

  assert.equal(closeCalls, 0);
  assert.equal(object.socket, activeSocket);
  assert.equal(object.connected, true);
  assert.equal(alarms.length, 1);
  assert.ok(alarms[0] > Date.now());
});

test('keepalive alarm reconnects when the upstream trade stream is stale', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  let closeCalls = 0;
  object.socket = { close() { closeCalls += 1; } };
  object.connected = true;
  object.connecting = false;
  object.lastAcceptedTradeMs = Date.now() - 31_000;
  object.current = { partial: false };

  await object.alarm();

  assert.equal(closeCalls, 1);
  assert.equal(object.socket, null);
  assert.equal(object.connected, false);
  assert.equal(object.current.partial, true);
  assert.equal(alarms.length, 1);
});

test('a replacement connection is blocked while close cleanup is in progress', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  object.closing = true;

  object.ensureConnected();

  assert.equal(object.socket, null);
  assert.equal(object.connecting, false);
});

test('queued messages from a closed socket are discarded before candle cleanup', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.connecting = false;
  object.sessionId = 'closing-session';

  object.queueSocketMessage(socket, trade(Date.now(), '90000'));
  await object.handleSocketClose(socket, { code: 1006, reason: 'closed', wasClean: false });
  await object.messageQueue;

  assert.equal(object.socket, null);
  assert.equal(object.connected, false);
  assert.equal(object.diagnostics.message_count, 0);
  assert.equal(object.current, null);
});

test('socket close waits for an in-flight message before persisting partial state', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.connecting = false;
  object.current = {
    open_time_ms: 1_800_000_000_000, open: 100, high: 102, low: 99, close: 101, volume: 1,
    first_trade_time_ms: 1_800_000_001_000, last_trade_time_ms: 1_800_000_040_000,
    partial: false, sequences: [], source_session: 'closing-session'
  };

  let release;
  object.messageQueue = new Promise((resolve) => { release = resolve; });
  const closing = object.handleSocketClose(socket, { code: 1006, reason: 'closed', wasClean: false });
  await Promise.resolve();

  assert.equal(object.socket, null);
  assert.equal(object.closing, true);
  object.ensureConnected();
  assert.equal(object.socket, null);

  release();
  await closing;
  assert.equal(object.closing, false);
  assert.equal(object.current.partial, true);
  assert.equal((await ctx.storage.get('current_candle')).partial, true);
});

test('socket close persists the active candle as partial', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.connecting = false;
  object.current = {
    open_time_ms: 1_800_000_000_000, open: 100, high: 102, low: 99, close: 101, volume: 1,
    first_trade_time_ms: 1_800_000_001_000, last_trade_time_ms: 1_800_000_040_000,
    partial: false, sequences: [], source_session: 'closing-session'
  };
  await object.handleSocketClose(socket, { code: 1006, reason: 'closed', wasClean: false });

  assert.equal(object.current.partial, true);
  assert.equal((await ctx.storage.get('current_candle')).partial, true);
});

test('socket close diagnostics persist across Durable Object reconstruction', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.connecting = false;

  await object.handleSocketClose(socket, { code: 1006, reason: 'network reset', wasClean: false });

  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  const health = restored.health();
  assert.equal(health.socket_diagnostics.last_close_code, 1006);
  assert.equal(health.socket_diagnostics.last_close_reason, 'network reset');
  assert.equal(health.socket_diagnostics.last_close_was_clean, false);
  assert.equal(health.socket_diagnostics.last_disconnect_cause, 'upstream_close');
  assert.ok(Number.isSafeInteger(health.socket_diagnostics.last_close_time_ms));
});

test('Durable Object reconstruction is detected and counted from persisted instance metadata', async () => {
  const { ctx } = makeContext();
  const first = new BtcCandleDurableObject(ctx, {});
  await first.restorePromise;
  const firstId = first.instanceId;
  assert.equal(first.diagnostics.instance_boot_count, 1);
  assert.equal(first.diagnostics.instance_restart_detected, false);

  const second = new BtcCandleDurableObject(ctx, {});
  await second.restorePromise;
  assert.notEqual(second.instanceId, firstId);
  assert.equal(second.diagnostics.previous_instance_id, firstId);
  assert.equal(second.diagnostics.instance_boot_count, 2);
  assert.equal(second.diagnostics.instance_restart_detected, true);
});

test('alarm diagnostics count and timestamp survive reconstruction', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  // Keep the alarm on the healthy-socket path so Node 22 never opens a real network socket.
  object.socket = { close() {} };
  object.connected = true;
  object.lastAcceptedTradeMs = Date.now();
  await object.alarm();
  await new Promise((resolve) => setImmediate(resolve));

  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  assert.equal(restored.diagnostics.alarm_count, 1);
  assert.ok(Number.isSafeInteger(restored.diagnostics.last_alarm_time_ms));
});

test('Durable Object reconstruction keeps the interrupted minute partial until a full minute is observed', async () => {
  const { ctx, inserted } = makeContext();
  const minute = 1_800_000_000_000;
  const first = new BtcCandleDurableObject(ctx, {});
  await first.restorePromise;
  first.sessionId = 'before-restart';
  first.current = {
    open_time_ms: minute, open: 100, high: 102, low: 99, close: 101, volume: 1.5,
    first_trade_time_ms: minute + 1_000, last_trade_time_ms: minute + 40_000,
    partial: false, sequences: [], source_session: 'before-restart'
  };
  await ctx.storage.put('current_candle', first.current);

  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  assert.equal(restored.current.partial, true);

  restored.sessionId = 'after-restart';
  restored.connectionOpenedAtMs = minute + 45_000;
  await restored.onMessage(trade(minute + 50_000, '103'), minute + 50_000);
  assert.equal(restored.current.partial, true);

  await restored.onMessage(trade(minute + 60_000 + 5_000, '104'), minute + 60_000 + 5_000);
  assert.equal(restored.current.partial, false);
  assert.equal(inserted.length, 0); // interrupted minute is never certified

  await restored.onMessage(trade(minute + 120_000 + 5_000, '105'), minute + 120_000 + 5_000);
  assert.equal(inserted.length, 1);
  assert.equal(inserted[0][0], minute + 60_000);
  assert.equal(inserted[0][8], 'after-restart');
});


test('stale-socket alarm drains an in-flight message before persisting partial state', async () => {
  const { ctx } = makeContext();
  const originalPut = ctx.storage.put.bind(ctx.storage);
  const partialWrites = [];
  ctx.storage.put = async (key, value) => {
    if (key === 'current_candle') partialWrites.push(structuredClone(value));
    return originalPut(key, value);
  };
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = { close() {} };
  object.socket = socket;
  object.connected = true;
  object.connecting = false;
  object.lastAcceptedTradeMs = Date.now() - 31_000;
  object.current = {
    open_time_ms: 1_800_000_000_000, open: 100, high: 102, low: 99, close: 101, volume: 1,
    first_trade_time_ms: 1_800_000_001_000, last_trade_time_ms: 1_800_000_040_000,
    partial: false, sequences: [], source_session: 'stale-session'
  };

  let release;
  object.messageQueue = new Promise((resolve) => { release = resolve; });
  const alarming = object.alarm();
  await Promise.resolve();

  assert.equal(object.socket, null);
  assert.equal(object.closing, true);
  assert.equal(partialWrites.length, 0);
  object.ensureConnected();
  assert.equal(object.socket, null);

  release();
  await alarming;
  assert.equal(object.closing, false);
  assert.equal(object.current.partial, true);
  assert.equal(partialWrites.length, 1);
  assert.equal(partialWrites[0].partial, true);
});


test('connect alarm times out a WebSocket handshake that never opens and schedules reconnect', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  let closeCalls = 0;
  object.socket = { close() { closeCalls += 1; } };
  object.connected = false;
  object.connecting = true;
  object.connectionAttemptStartedAtMs = Date.now() - 31_000;

  await object.alarm();

  assert.equal(closeCalls, 1);
  assert.equal(object.socket, null);
  assert.equal(object.connecting, false);
  assert.equal(object.connectionAttemptStartedAtMs, null);
  assert.equal(object.lastError, 'upstream_connect_timeout');
  assert.equal(alarms.length, 1);
  assert.ok(alarms[0] > Date.now());
});

test('connect alarm keeps a pending handshake alive until its timeout window expires', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  let closeCalls = 0;
  object.socket = { close() { closeCalls += 1; } };
  object.connected = false;
  object.connecting = true;
  object.connectionAttemptStartedAtMs = Date.now() - 5_000;

  await object.alarm();

  assert.equal(closeCalls, 0);
  assert.notEqual(object.socket, null);
  assert.equal(object.connecting, true);
  assert.equal(alarms.length, 1);
  assert.ok(alarms[0] > Date.now());
});

test('candles endpoint exposes a separate live forming candle and server mark', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  const open = Math.floor(now / 60_000) * 60_000;
  const firstTrade = open + 100;
  const lastTrade = Math.max(firstTrade, now - 500);
  object.connected = true;
  object.socket = {};
  object.current = {
    open_time_ms: open, open: 100, high: 105, low: 98, close: 103, volume: 2,
    first_trade_time_ms: firstTrade, last_trade_time_ms: lastTrade,
    partial: false, sequences: [], source_session: 'live-session'
  };
  object.lastAcceptedTradeMs = lastTrade;

  const response = await object.fetch(new Request('https://do.internal/candles?limit=10'));
  const body = await response.json();

  assert.equal(response.status, 200);
  assert.equal(body.candles.length, 0);
  assert.equal(body.forming_candle.open_time_ms, open);
  assert.equal(body.forming_candle.partial, false);
  assert.equal(body.last_price, 103);
  assert.equal(body.last_trade_time_ms, lastTrade);
  assert.equal(body.upstream_connected, true);
  assert.ok(Number.isSafeInteger(body.server_time_ms));
});

