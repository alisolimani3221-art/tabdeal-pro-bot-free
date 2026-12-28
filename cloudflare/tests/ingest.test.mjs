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

test('reconnect mid-minute cannot certify that partial minute, but next fully observed minute can', async () => {
  const { ctx, inserted } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const minute = 1_800_000_000_000;
  object.connectionOpenedAtMs = minute + 20_000;
  object.streamSessions.open("session-A", minute + 20_000);
  await object.onMessage(trade(minute + 30_000, '90000'), minute + 30_000);
  assert.equal(object.current.partial, true);

  // Simulate a disconnect and a reconnect after the next minute has already begun.
  object.streamSessions.close("session-A", minute + 60_000);
  object.connectionOpenedAtMs = minute + 60_000 + 5_000;
  object.streamSessions.open("session-B", minute + 60_000 + 5_000);
  await object.onMessage(trade(minute + 60_000 + 10_000, '90010'), minute + 60_000 + 10_000);
  assert.equal(object.current.partial, true);

  await object.onMessage(trade(minute + 120_000 + 10_000, '90020'), minute + 120_000 + 10_000);
  assert.equal(object.current.partial, false);

  await object.onMessage(trade(minute + 180_000 + 10_000, '90030'), minute + 180_000 + 10_000);
  assert.equal(inserted.length, 1);
  assert.equal(inserted[0][0], minute + 120_000);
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

  await object.handleSocketClose(oldSocket);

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

test('atomic snapshot returns readiness and candle history from one DO read', async () => {
  const { ctx } = makeContext();
  const now = Math.floor(Date.now() / 60_000) * 60_000;
  const rows = Array.from({ length: 23 }, (_, i) => ({
    open_time_ms: now - (23 - i) * 60_000,
    open: 100 + i, high: 102 + i, low: 99 + i, close: 101 + i,
    volume: 1, first_trade_time_ms: now - (23 - i) * 60_000 + 1000,
    last_trade_time_ms: now - (23 - i) * 60_000 + 2000,
    source_session: 'test-session', status: 'complete',
  }));
  ctx.storage.sql.exec = () => ({ toArray: () => rows.slice().reverse() });
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  object.connected = true;
  object.current = {
    open_time_ms: now, open: 123, high: 125, low: 122, close: 124,
    volume: 2, first_trade_time_ms: now + 1000,
    last_trade_time_ms: now + 2000, partial: false,
  };
  object.lastAcceptedTradeMs = Date.now();
  const response = await object.fetch(new Request('https://do.internal/snapshot?limit=23'));
  assert.equal(response.status, 200);
  const snapshot = await response.json();
  assert.equal(snapshot.ready, true);
  assert.equal(snapshot.upstream_connected, true);
  assert.equal(snapshot.contiguous_closed_candles, 23);
  assert.equal(snapshot.candles.length, 23);
  assert.equal(snapshot.last_closed_open_time_ms, rows[22].open_time_ms);
  assert.equal(snapshot.forming_candle.open_time_ms, now);
  assert.equal(snapshot.forming_candle.partial, false);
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
  object.streamSessions.open('session-B', minute);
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
  object.primaryLastTradeMs = object.lastAcceptedTradeMs;
  object.connectionOpenedAtMs = object.lastAcceptedTradeMs;

  await object.alarm();

  assert.equal(closeCalls, 0);
  assert.equal(object.socket, activeSocket);
  assert.equal(object.connected, true);
  assert.equal(alarms.length, 1);
  assert.ok(alarms[0] > Date.now() + 15_000);
  assert.ok(alarms[0] <= Date.now() + 25_000);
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
  object.primaryLastTradeMs = object.lastAcceptedTradeMs;
  object.current = { partial: false };
  object.sessionId = "session-stale";
  object.instanceId = "instance-test";

  await object.alarm();

  assert.equal(object.diagnostics.last_socket_lost_without_close_reason, "keepalive_trade_timeout");
  assert.equal(object.diagnostics.last_socket_lost_session_id, "session-stale");
  assert.equal(object.diagnostics.last_socket_lost_instance_id, "instance-test");
  assert.equal(closeCalls, 1);
  assert.equal(object.socket, null);
  assert.equal(object.connected, false);
  assert.equal(object.current.partial, true);
  assert.equal(alarms.length, 1);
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
  await new Promise((resolve) => setImmediate(resolve));

  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  const health = restored.health();
  assert.equal(health.socket_diagnostics.last_close_code, 1006);
  assert.equal(health.socket_diagnostics.last_close_reason, 'network reset');
  assert.equal(health.socket_diagnostics.last_close_was_clean, false);
  assert.equal(health.socket_diagnostics.last_disconnect_cause, 'upstream_close');
  assert.ok(Number.isSafeInteger(health.socket_diagnostics.last_close_time_ms));
});

test('alarm diagnostics count and timestamp survive reconstruction', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  // Keep the alarm on the healthy-socket path so Node 22 never opens a real network socket.
  object.socket = { close() {} };
  object.connected = true;
  object.lastAcceptedTradeMs = Date.now();
  object.primaryLastTradeMs = object.lastAcceptedTradeMs;
  object.connectionOpenedAtMs = object.lastAcceptedTradeMs;
  await object.alarm();
  await new Promise((resolve) => setImmediate(resolve));

  const restored = new BtcCandleDurableObject(ctx, {});
  await restored.restorePromise;
  assert.equal(restored.diagnostics.alarm_count, 1);
  assert.ok(Number.isSafeInteger(restored.diagnostics.last_alarm_time_ms));
});


test('read-only candle API exposes the live forming bucket separately from closed history', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  object.connected = true;
  object.connecting = false;
  object.lastAcceptedTradeMs = now;
  object.current = {
    open_time_ms: Math.floor(now / 60_000) * 60_000,
    open: 100, high: 102, low: 99, close: 101.5, volume: 4,
    first_trade_time_ms: now - 20_000, last_trade_time_ms: now,
    partial: false, source_session: 'test-session', sequences: [],
  };

  const candlesResponse = await object.fetch(new Request('https://do.internal/candles?limit=100'));
  const candles = await candlesResponse.json();
  assert.deepEqual(candles.candles, []);
  assert.equal(candles.forming_candle.open_time_ms, object.current.open_time_ms);
  assert.equal(candles.forming_candle.close, 101.5);
  assert.equal(candles.forming_candle.partial, false);
  assert.equal(candles.last_price, 101.5);
  assert.equal(candles.last_trade_time_ms, now);
  assert.equal(candles.upstream_connected, true);

  const readinessResponse = await object.fetch(new Request('https://do.internal/readiness'));
  const readiness = await readinessResponse.json();
  assert.equal(readiness.forming_candle.close, 101.5);
  assert.equal(readiness.last_price, 101.5);
  assert.equal(readiness.upstream_connected, true);
});


test('orderly Tabdeal reconnect request uses short rotation delay without increasing failure backoff', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.connecting = false;
  object.failures = 4;
  const before = Date.now();

  await object.handleSocketClose(socket, { code: 1000, reason: 'please reconnect', wasClean: true });

  assert.equal(object.connected, false);
  assert.equal(object.failures, 4);
  assert.equal(object.diagnostics.last_disconnect_cause, 'upstream_requested_rotation');
  assert.equal(object.diagnostics.normal_rotation_count, 1);
  assert.ok(alarms[0] >= before + 1_000);
  assert.ok(alarms[0] <= before + 1_500);
});

test('abnormal upstream close still uses exponential failure backoff', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const socket = {};
  object.socket = socket;
  object.connected = true;
  object.connecting = false;
  object.failures = 0;
  const before = Date.now();

  await object.handleSocketClose(socket, { code: 1006, reason: '', wasClean: false });

  assert.equal(object.failures, 1);
  assert.ok(alarms[0] >= before + 5_000);
  assert.ok(alarms[0] <= before + 6_250);
});


test('runtime instance identity is refreshed on Durable Object reconstruction', async () => {
  const { ctx } = makeContext();
  const first = new BtcCandleDurableObject(ctx, {});
  await first.restorePromise;
  const firstId = first.diagnostics.instance_id;
  assert.ok(firstId);
  assert.equal(first.diagnostics.instance_reconstruction_detected, false);

  const second = new BtcCandleDurableObject(ctx, {});
  await second.restorePromise;
  assert.notEqual(second.diagnostics.instance_id, firstId);
  assert.equal(second.diagnostics.previous_instance_id, firstId);
  assert.equal(second.diagnostics.instance_reconstruction_detected, true);
  assert.equal(second.diagnostics.instance_boot_count, 2);
});

test('socket open records the trigger that caused the reconnect', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  let handlers = {};
  globalThis.WebSocket = class {
    constructor() { this.sent = []; handlers = {}; }
    addEventListener(name, callback) { handlers[name] = callback; }
    send(value) { this.sent.push(value); }
    close() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    object.ensureConnected('test_public_read');
    handlers.open();
    assert.equal(object.diagnostics.last_open_reason, 'test_public_read');
    assert.equal(object.diagnostics.last_open_instance_id, object.instanceId);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('scheduled tick replaces a connected socket that has stopped producing valid trades', async () => {
  const { ctx, alarms } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  let constructed = 0;
  globalThis.WebSocket = class {
    constructor() { constructed += 1; }
    addEventListener() {}
    close() {}
    send() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    let oldCloseCalls = 0;
    object.socket = { close() { oldCloseCalls += 1; } };
    object.connected = true;
    object.connecting = false;
    object.lastAcceptedTradeMs = Date.now() - 31_000;
    object.primaryLastTradeMs = object.lastAcceptedTradeMs;
    object.connectionOpenedAtMs = object.lastAcceptedTradeMs - 60_000;
    object.current = { partial: false };
    object.sessionId = "stale-session";

    const response = await object.fetch(new Request("https://do.internal/tick"));
    const body = await response.json();

    assert.equal(response.status, 200);
    assert.equal(oldCloseCalls, 1);
    assert.equal(constructed, 1);
    assert.equal(object.connected, false);
    assert.equal(object.connecting, true);
    assert.equal(object.current.partial, true);
    assert.equal(object.diagnostics.last_disconnect_cause, "scheduled_watchdog_trade_timeout");
    assert.equal(object.diagnostics.last_socket_lost_session_id, "stale-session");
    assert.equal(body.state, "connecting");
    assert.equal(alarms.length, 1);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('normal primary rotation promotes a fresh overlapping backup without partializing the candle', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  const primary = {};
  const backup = {};
  object.socket = primary;
  object.connected = true;
  object.sessionId = 'primary-session';
  object.connectionOpenedAtMs = now - 360_000;
  object.lastAcceptedTradeMs = now - 1_000;
  object.streamSessions.open('primary-session', now - 360_000);
  object.backupSocket = backup;
  object.backupConnected = true;
  object.backupSessionId = 'backup-session';
  object.backupOpenedAtMs = now - 180_000;
  object.backupLastTradeMs = now - 1_000;
  object.streamSessions.open('backup-session', now - 180_000);
  object.current = { open_time_ms: Math.floor((now - 30_000) / 60_000) * 60_000, partial: false };
  let closeCount = 0;
  primary.close = () => { closeCount += 1; };

  await object.handleSocketClose(primary, { code: 1000, reason: 'please reconnect', wasClean: true });

  assert.equal(object.socket, backup);
  assert.equal(object.connected, true);
  assert.equal(object.sessionId, 'backup-session');
  assert.equal(object.backupSocket, null);
  assert.equal(object.current.partial, false);
  assert.equal(object.streamSessions.isActive('backup-session'), true);
  assert.equal(object.streamSessions.isActive('primary-session'), false);
  assert.equal(closeCount, 0);
});

test('watchdog promotes a fresh backup instead of invalidating the current candle', async () => {
  const { ctx, alarms } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  const primary = { close() {} };
  const backup = { close() {} };
  object.socket = primary;
  object.connected = true;
  object.sessionId = 'primary-watchdog';
  object.connectionOpenedAtMs = now - 240_000;
  object.streamSessions.open('primary-watchdog', now - 240_000);
  object.backupSocket = backup;
  object.backupConnected = true;
  object.backupSessionId = 'backup-watchdog';
  object.backupOpenedAtMs = now - 60_000;
  object.backupLastTradeMs = now - 500;
  object.streamSessions.open('backup-watchdog', now - 60_000);
  object.primaryLastTradeMs = now - 31_000;
  object.lastAcceptedTradeMs = now - 500;
  object.current = { partial: false };

  await object.alarm();

  assert.equal(object.socket, backup);
  assert.equal(object.connected, true);
  assert.equal(object.sessionId, 'backup-watchdog');
  assert.equal(object.current.partial, false);
  assert.equal(object.streamSessions.isActive('backup-watchdog'), true);
  assert.equal(object.streamSessions.isActive('primary-watchdog'), false);
  assert.equal(alarms.length, 1);
});

test('overlapping backup trades are merged into OHLCV before promotion', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  let handlers = {};
  let backup;
  globalThis.WebSocket = class {
    constructor() { backup = this; this.sent = []; }
    addEventListener(name, callback) { handlers[name] = callback; }
    send(value) { this.sent.push(value); }
    close() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    const primary = {};
    object.socket = primary;
    object.connected = true;
    object.sessionId = "primary-session";
    object.connectionOpenedAtMs = Date.now() - 240_000;
    object.primaryLastTradeMs = Date.now() - 10_000;
    object.streamSessions.open(object.sessionId, object.connectionOpenedAtMs);
    object.ensureBackupConnected();
    handlers.open();
    assert.equal(object.backupConnected, true);
    assert.deepEqual(backup.sent, ['BTC_USDT']);
    const now = Date.now();
    handlers.message({ data: trade(now, '90000') });
    await object.messageQueue;
    assert.ok(Math.abs(object.backupLastTradeMs - now) <= 1_000);
    assert.equal(object.current.close, 90000);
    assert.equal(object.current.source_session, object.backupSessionId);
    assert.equal(object.lastAcceptedTradeMs, now);
    assert.equal(object.primaryLastTradeMs, now - 10_000);
    assert.equal(object.streamSessions.isActive(object.backupSessionId), true);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('promoted backup continues delivering trades and handles its own close event', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  const listeners = {};
  let backupSocket;
  globalThis.WebSocket = class {
    constructor() { backupSocket = this; }
    addEventListener(name, callback) { listeners[name] = callback; }
    send() {}
    close() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    const primary = {};
    object.socket = primary;
    object.connected = true;
    object.sessionId = 'primary-before-promotion';
    object.connectionOpenedAtMs = Date.now() - 240_000;
    object.lastAcceptedTradeMs = Date.now() - 1_000;
    object.streamSessions.open(object.sessionId, object.connectionOpenedAtMs);
    object.ensureBackupConnected();
    listeners.open();
    const now = Date.now();
    listeners.message({ data: trade(now, '90000') });
    const backupSession = object.backupSessionId;
    let received = 0;
    object.onMessage = async () => { received += 1; };
    await object.handleSocketClose(primary, { code: 1000, reason: 'please reconnect', wasClean: true });
    assert.equal(object.socket, backupSocket);
    assert.equal(object.sessionId, backupSession);
    listeners.message({ data: trade(now + 1_000, '90001') });
    await object.messageQueue;
    assert.equal(received, 2);
    await listeners.close({ code: 1000, reason: 'please reconnect', wasClean: true });
    assert.equal(object.connected, false);
    assert.equal(object.streamSessions.isActive(backupSession), false);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('silent backup session is closed and excluded from minute coverage', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  const backup = { close() {} };
  object.socket = {};
  object.connected = true;
  object.backupSocket = backup;
  object.backupConnected = true;
  object.backupSessionId = 'silent-backup';
  object.backupOpenedAtMs = now - 240_000;
  object.backupLastTradeMs = now - 31_000;
  object.streamSessions.open('silent-backup', now - 240_000);

  await object.alarm();

  assert.equal(object.backupSocket, null);
  assert.equal(object.backupConnected, false);
  assert.equal(object.streamSessions.isActive('silent-backup'), false);
  assert.equal(object.streamSessions.coversMinute(now - 60_000, now), false);
});


test('backup that never delivered a valid trade cannot leave an open coverage interval', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  object.socket = {};
  object.connected = true;
  object.backupSocket = { close() {} };
  object.backupConnected = true;
  object.backupSessionId = 'never-traded-backup';
  object.backupOpenedAtMs = now - 60_000;
  object.backupLastTradeMs = null;
  object.streamSessions.open('never-traded-backup', now - 60_000);

  await object.alarm();

  assert.equal(object.backupSocket, null);
  assert.equal(object.streamSessions.isActive('never-traded-backup'), false);
  assert.equal(object.streamSessions.coversMinute(now - 60_000, now), false);
});


test('shadow stream failures use an independent exponential retry delay', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  const handlers = {};
  globalThis.WebSocket = class {
    constructor() {}
    addEventListener(name, callback) { handlers[name] = callback; }
    send() {}
    close() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    object.socket = {};
    object.connected = true;
    object.connectionOpenedAtMs = Date.now() - 240_000;
    object.ensureBackupConnected();
    handlers.open();
    const before = Date.now();
    handlers.close({ code: 1006, reason: 'reset', wasClean: false });
    assert.equal(object.backupSocket, null);
    assert.equal(object.backupFailures, 1);
    assert.ok(object.backupNextAttemptAtMs >= before + 5_000);
    assert.ok(object.backupNextAttemptAtMs <= before + 6_250);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('mirrored primary and backup copies of one trade count only once', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const minute = Math.floor(Date.now() / 60_000) * 60_000;
  object.sessionId = "primary";
  object.connectionOpenedAtMs = minute - 10_000;
  object.primaryLastTradeMs = minute + 10_000;
  object.streamSessions.open("primary", minute - 10_000);
  object.backupSessionId = "backup";
  object.backupOpenedAtMs = minute - 5_000;
  object.backupConnected = true;
  object.streamSessions.open("backup", minute - 5_000);
  const event = JSON.stringify({ trade: { symbol: "BTC_USDT", id: "trade-77", price: "90000", amount: "0.01", updated: minute + 20_000 } });

  await object.onMessage(event, minute + 20_000, "primary", "primary");
  await object.onMessage(event, minute + 20_000, "backup", "backup");

  assert.equal(object.current.volume, 0.01);
  assert.equal(object.current.event_signatures.length, 1);
});

test('distinct trade IDs with identical time price and quantity both contribute to volume', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const minute = Math.floor(Date.now() / 60_000) * 60_000;
  object.sessionId = "primary";
  object.connectionOpenedAtMs = minute - 10_000;
  object.streamSessions.open("primary", minute - 10_000);
  const first = JSON.stringify({ trade: { symbol: "BTC_USDT", id: "trade-1", price: "90000", amount: "0.01", updated: minute + 20_000 } });
  const second = JSON.stringify({ trade: { symbol: "BTC_USDT", id: "trade-2", price: "90000", amount: "0.01", updated: minute + 20_000 } });

  await object.onMessage(first, minute + 20_000, "primary", "primary");
  await object.onMessage(second, minute + 20_000, "primary", "primary");

  assert.equal(object.current.volume, 0.02);
  assert.equal(object.current.event_signatures.length, 2);
});

test('late unique backup print refines OHLCV without moving the latest close backwards', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const minute = Math.floor(Date.now() / 60_000) * 60_000;
  object.sessionId = "primary";
  object.connectionOpenedAtMs = minute - 10_000;
  object.streamSessions.open("primary", minute - 10_000);
  object.reconnectPending = false;
  await object.onMessage(trade(minute + 40_000, "90010"), minute + 40_000, "primary", "primary");
  await object.onMessage(trade(minute + 20_000, "89990"), minute + 40_000, "backup", "backup");

  assert.equal(object.current.high, 90010);
  assert.equal(object.current.low, 89990);
  assert.equal(object.current.close, 90010);
  assert.equal(object.current.volume, 0.02);
  assert.equal(object.current.partial, false);
});


test('scheduled tick promotes fresh backup even while global feed freshness is current', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  globalThis.WebSocket = class {
    constructor() {}
    addEventListener() {}
    close() {}
    send() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    const primary = { close() {} };
    const backup = { close() {} };
    const now = Date.now();
    object.socket = primary;
    object.connected = true;
    object.sessionId = "tick-primary";
    object.connectionOpenedAtMs = now - 240_000;
    object.primaryLastTradeMs = now - 31_000;
    object.backupSocket = backup;
    object.backupConnected = true;
    object.backupSessionId = "tick-backup";
    object.backupOpenedAtMs = now - 60_000;
    object.backupLastTradeMs = now - 500;
    object.lastAcceptedTradeMs = now - 500;
    object.streamSessions.open("tick-primary", now - 240_000);
    object.streamSessions.open("tick-backup", now - 60_000);

    const response = await object.fetch(new Request("https://do.internal/tick"));

    assert.equal(response.status, 200);
    assert.equal(object.socket, backup);
    assert.equal(object.sessionId, "tick-backup");
    assert.equal(object.primaryLastTradeMs, now - 500);
    assert.equal(object.connected, true);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('health reports primary and shadow freshness separately', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = Date.now();
  object.connected = true;
  object.primaryLastTradeMs = now - 31_000;
  object.backupSocket = {};
  object.backupConnected = true;
  object.backupLastTradeMs = now;
  object.streamSessions.open("health-primary", now - 60_000);
  object.streamSessions.open("health-backup", now - 30_000);

  const health = object.health();

  assert.equal(health.primary_last_trade_time_ms, now - 31_000);
  assert.equal(health.backup_connected, true);
  assert.equal(health.backup_last_trade_time_ms, now);
  assert.equal(health.active_stream_count, 2);
});


test('out-of-order backup trades cannot roll back backup freshness', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  let handlers = {};
  globalThis.WebSocket = class {
    constructor() { handlers = {}; }
    addEventListener(name, callback) { handlers[name] = callback; }
    send() {}
    close() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    object.socket = {};
    object.connected = true;
    object.connectionOpenedAtMs = Date.now() - 240_000;
    object.ensureBackupConnected();
    handlers.open();
    const newest = Date.now() - 1_000;
    handlers.message({ data: trade(newest, '90000') });
    await object.messageQueue;
    handlers.message({ data: trade(newest - 4_000, '89999') });
    await object.messageQueue;
    assert.equal(object.backupLastTradeMs, newest);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


// Keep watchdog ordering deterministic when stream callbacks are queued.
test('scheduled tick drains accepted primary messages before deciding the stream is stale', async () => {
  const { ctx } = makeContext();
  const originalWebSocket = globalThis.WebSocket;
  globalThis.WebSocket = class {
    constructor() {}
    addEventListener() {}
    close() {}
    send() {}
  };
  try {
    const object = new BtcCandleDurableObject(ctx, {});
    await object.restorePromise;
    const primary = { close() {} };
    const backup = { close() {} };
    const now = Date.now();
    object.socket = primary;
    object.connected = true;
    object.sessionId = "tick-queued-primary";
    object.connectionOpenedAtMs = now - 240_000;
    object.primaryLastTradeMs = now - 31_000;
    object.backupSocket = backup;
    object.backupConnected = true;
    object.backupSessionId = "tick-queued-backup";
    object.backupOpenedAtMs = now - 60_000;
    object.backupLastTradeMs = now - 500;
    object.streamSessions.open("tick-queued-primary", now - 240_000);
    object.streamSessions.open("tick-queued-backup", now - 60_000);

    let releaseQueue;
    object.messageQueue = new Promise((resolve) => { releaseQueue = resolve; })
      .then(() => { object.primaryLastTradeMs = Date.now(); });

    const tick = object.fetch(new Request("https://do.internal/tick"));
    await Promise.resolve();
    releaseQueue();
    const response = await tick;

    assert.equal(response.status, 200);
    assert.equal(object.socket, primary);
    assert.equal(object.sessionId, "tick-queued-primary");
    assert.ok(Date.now() - object.primaryLastTradeMs <= 1_000);
    assert.equal(object.backupSocket, backup);
  } finally {
    if (originalWebSocket === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = originalWebSocket;
  }
});


test('retires a backup socket whose WebSocket handshake never opens', async () => {
  const { ctx } = makeContext();
  const object = new BtcCandleDurableObject(ctx, {});
  await object.restorePromise;
  const now = 1_800_000_000_000;
  const originalNow = Date.now;
  let closeArgs = null;
  object.connected = true;
  object.socket = {};
  object.connectionOpenedAtMs = now - 1_000;
  object.primaryLastTradeMs = now;
  object.backupSocket = { close: (...args) => { closeArgs = args; } };
  object.backupConnected = false;
  object.backupConnectStartedAtMs = now - 31_000;
  Date.now = () => now;
  try {
    await object.alarm();
  } finally {
    Date.now = originalNow;
  }
  assert.deepEqual(closeArgs, [1011, 'backup_handshake_timeout']);
  assert.equal(object.backupSocket, null);
  assert.equal(object.backupConnected, false);
  assert.equal(object.backupConnectStartedAtMs, null);
  assert.ok(object.backupNextAttemptAtMs > now);
  assert.equal(object.diagnostics.backup_last_error, 'backup_handshake_timeout');
});
