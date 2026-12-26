import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/worker.js";

function candle(open_time_ms, overrides = {}) {
  return { open_time_ms, open: 100, high: 105, low: 98, close: 103, volume: 2,
    first_trade_time_ms: open_time_ms + 1_000, last_trade_time_ms: open_time_ms + 58_000,
    source_session: "session", status: "complete", ...overrides };
}

function environment(primary, backup) {
  const values = { BTC_USDT: primary, "BTC_USDT:backup": backup };
  return { BTC_CANDLES: {
    idFromName: (name) => name,
    get: (id) => ({ fetch: async (request) => {
      const url = new URL(request);
      const value = values[id];
      if (url.pathname === "/health") return Response.json(value.health);
      if (url.pathname === "/candles") {
        const now = Date.now();
        const open = Math.floor(now / 60_000) * 60_000;
        const lastTrade = Math.max(open + 1_000, now - 1_000);
        const live = value.live || {
          forming_candle: { open_time_ms: open, open: 100, high: 105, low: 98, close: 103,
            volume: 2, first_trade_time_ms: open + 500, last_trade_time_ms: lastTrade,
            partial: false, source_session: "live-session" },
          last_price: 103, last_trade_time_ms: lastTrade,
          upstream_connected: value.health.upstream === "connected", server_time_ms: now
        };
        return Response.json({ candles: value.candles, ...live });
      }
      return Response.json({ ok: true });
    } })
  } };
}

function healthy(now = Date.now()) {
  return { upstream: "connected", last_accepted_trade_time_ms: now - 1_000,
    reconnect_failures: 0, current_candle_partial: false, last_error: null,
    socket_diagnostics: {} };
}

test("public candles fail over to backup and never sum duplicate volumes", async () => {
  const t = 1_800_000_000_000;
  const env = environment(
    { health: healthy(), candles: [candle(t), candle(t + 120_000)] },
    { health: healthy(), candles: [candle(t), candle(t + 60_000)] }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/candles?interval=1m&limit=100"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.equal(body.candles.length, 3);
  assert.equal(body.candles[0].volume, 2);
  assert.equal(body.candles[0].selected_source, "corroborated");
  assert.equal(body.candles[1].selected_source, "backup");
  assert.equal(body.upstream_connected, true);
  assert.equal(body.forming_candle.partial, false);
  assert.equal(body.last_price, body.forming_candle.close);
});

test("readiness uses contiguous merged candles and at least one fresh complete source", async () => {
  const now = Date.now();
  const t = Math.floor((now - 23 * 60_000) / 60_000) * 60_000;
  const primaryRows = Array.from({ length: 12 }, (_, i) => candle(t + i * 120_000));
  const backupRows = Array.from({ length: 11 }, (_, i) => candle(t + (i * 2 + 1) * 60_000));
  const env = environment(
    { health: healthy(now), candles: primaryRows },
    { health: { ...healthy(now), upstream: "disconnected" }, candles: backupRows }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.equal(body.contiguous_closed_candles, 23);
  assert.equal(body.ready, true, JSON.stringify(body));
  assert.deepEqual(body.ready_sources, ["primary"]);
});

test("readiness rejects live snapshot when forming candle is not adjacent to closed history", async () => {
  const now = Date.now();
  const t = Math.floor((now - 24 * 60_000) / 60_000) * 60_000;
  const rows = Array.from({ length: 23 }, (_, i) => candle(t + i * 60_000));
  const env = environment(
    { health: healthy(now), candles: rows },
    { health: { ...healthy(now), upstream: "disconnected" }, candles: rows }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const body = await response.json();
  assert.equal(body.contiguous_closed_candles, 23);
  assert.equal(body.ready, false);
  assert.equal(body.upstream_connected, false);
  assert.equal(body.forming_candle, null);
});

test("readiness stays blocked when every stream is stale or disconnected", async () => {
  const t = 1_800_000_000_000;
  const rows = Array.from({ length: 23 }, (_, i) => candle(t + i * 60_000));
  const stale = { ...healthy(), upstream: "disconnected" };
  const env = environment({ health: stale, candles: rows }, { health: stale, candles: rows });
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const body = await response.json();
  assert.equal(body.contiguous_closed_candles, 23);
  assert.equal(body.ready, false);
  assert.deepEqual(body.ready_sources, []);
});

test("health exposes both streams while retaining the read-only contract", async () => {
  const env = environment({ health: healthy(), candles: [] },
    { health: { ...healthy(), upstream: "disconnected" }, candles: [] });
  const response = await worker.fetch(new Request("https://worker.test/health"), env);
  const body = await response.json();
  assert.equal(body.upstream, "connected");
  assert.equal(body.redundant_streams, true);
  assert.equal(body.trading_enabled, false);
  assert.equal(body.streams.primary.upstream, "connected");
  assert.equal(body.streams.backup.upstream, "disconnected");
});

test("non-GET requests remain rejected", async () => {
  let touched = false;
  const env = { BTC_CANDLES: { idFromName() { touched = true; }, get() { touched = true; } } };
  const response = await worker.fetch(new Request("https://worker.test/health", { method: "POST" }), env);
  assert.equal(response.status, 405);
  assert.equal(touched, false);
});

test("merged candle API enforces the requested result limit", async () => {
  const t = 1_800_000_000_000;
  const env = environment(
    { health: healthy(), candles: [candle(t), candle(t + 120_000)] },
    { health: healthy(), candles: [candle(t + 60_000)] }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/candles?interval=1m&limit=1"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.equal(body.candles.length, 1);
  assert.equal(body.candles[0].open_time_ms, t + 120_000);
});

test("aggregate diagnostics report degraded redundancy when only one stream is ready", async () => {
  const env = environment(
    { health: { ...healthy(), upstream: "disconnected", reconnect_failures: 2, current_candle_partial: true }, candles: [] },
    { health: healthy(), candles: [] }
  );
  const response = await worker.fetch(new Request("https://worker.test/diagnostics"), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.equal(body.diagnosis.code, "redundancy_degraded");
  assert.deepEqual(body.stream_diagnoses.primary.code, "reconnect_failing");
  assert.deepEqual(body.stream_diagnoses.backup.code, "stream_healthy");
});

test("aggregate diagnostics identify both streams as healthy only when both are ready", async () => {
  const env = environment(
    { health: healthy(), candles: [] },
    { health: healthy(), candles: [] }
  );
  const response = await worker.fetch(new Request("https://worker.test/diagnostics"), env);
  const body = await response.json();
  assert.equal(body.diagnosis.code, "redundant_streams_healthy");
  assert.equal(body.diagnosis.certainty, "high");
});

test("backup keeps readiness available during primary Durable Object fetch failure and recovers redundancy", async () => {
  const now = Date.now();
  const t = Math.floor((now - 23 * 60_000) / 60_000) * 60_000;
  const rows = Array.from({ length: 23 }, (_, i) => candle(t + i * 60_000));
  let primaryAvailable = false;
  const values = {
    BTC_USDT: { health: healthy(now), candles: rows },
    "BTC_USDT:backup": { health: healthy(now), candles: rows }
  };
  const env = { BTC_CANDLES: {
    idFromName: (name) => name,
    get: (id) => ({ fetch: async (request) => {
      if (id === "BTC_USDT" && !primaryAvailable) throw new Error("simulated_primary_fetch_failure");
      const url = new URL(request);
      const value = values[id];
      if (url.pathname === "/health") return Response.json(value.health);
      if (url.pathname === "/candles") {
        const serverTime = Date.now();
        const open = Math.floor(serverTime / 60_000) * 60_000;
        const lastTrade = Math.max(open + 1_000, serverTime - 1_000);
        return Response.json({ candles: value.candles,
          forming_candle: { open_time_ms: open, open: 100, high: 105, low: 98, close: 103,
            volume: 2, first_trade_time_ms: open + 500, last_trade_time_ms: lastTrade,
            partial: false, source_session: "backup-live" },
          last_price: 103, last_trade_time_ms: lastTrade,
          upstream_connected: value.health.upstream === "connected", server_time_ms: serverTime
        });
      }
      return Response.json({ ok: true });
    } })
  } };

  const readiness = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const duringFailure = await readiness.json();
  assert.equal(duringFailure.ready, true);
  assert.deepEqual(duringFailure.ready_sources, ["backup"]);
  assert.equal(duringFailure.contiguous_closed_candles, 23);

  primaryAvailable = true;
  const diagnostics = await worker.fetch(new Request("https://worker.test/diagnostics"), env);
  const afterRecovery = await diagnostics.json();
  assert.equal(afterRecovery.diagnosis.code, "redundant_streams_healthy");
  assert.equal(afterRecovery.streams.primary.upstream, "connected");
  assert.equal(afterRecovery.streams.backup.upstream, "connected");
});

test("readiness is blocked when two sources disagree on one of the latest 23 candles", async () => {
  const now = Date.now();
  const t = Math.floor((now - 23 * 60_000) / 60_000) * 60_000;
  const primaryRows = Array.from({ length: 23 }, (_, i) => candle(t + i * 60_000));
  const backupRows = primaryRows.map((row) => ({ ...row }));
  backupRows[22] = { ...backupRows[22], close: backupRows[22].close + 1 };
  const env = environment(
    { health: healthy(now), candles: primaryRows },
    { health: healthy(now), candles: backupRows }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.equal(body.conflict_count, 1);
  assert.equal(body.contiguous_closed_candles, 22);
  assert.equal(body.ready, false);
});

test("candle API reports a quarantined source conflict instead of choosing a winner", async () => {
  const t = 1_800_000_000_000;
  const env = environment(
    { health: healthy(), candles: [candle(t)] },
    { health: healthy(), candles: [candle(t, { volume: 9 })] }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/candles?interval=1m&limit=100"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.deepEqual(body.candles, []);
  assert.equal(body.conflicts.length, 1);
  assert.equal(body.conflicts[0].reason, "source_candle_conflict");
});

test("candle API preserves conflicts when every returned minute is quarantined", async () => {
  const t = 1_800_000_000_000;
  const primaryRows = Array.from({ length: 3 }, (_, i) => candle(t + i * 60_000));
  const backupRows = primaryRows.map((row) => ({ ...row, close: row.close + 1 }));
  const env = environment(
    { health: healthy(), candles: primaryRows },
    { health: healthy(), candles: backupRows }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/candles?interval=1m&limit=2"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.deepEqual(body.candles, []);
  assert.deepEqual(body.conflicts.map((row) => row.open_time_ms), [t + 60_000, t + 120_000]);
});

test("candle API applies limit across mixed valid candles and conflict minutes", async () => {
  const t = 1_800_000_000_000;
  const primaryRows = [candle(t), candle(t + 60_000), candle(t + 120_000)];
  const backupRows = [
    candle(t),
    candle(t + 60_000, { volume: 7 }),
    candle(t + 120_000)
  ];
  const env = environment(
    { health: healthy(), candles: primaryRows },
    { health: healthy(), candles: backupRows }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/candles?interval=1m&limit=2"
  ), env);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.deepEqual(body.candles.map((row) => row.open_time_ms), [t + 120_000]);
  assert.deepEqual(body.conflicts.map((row) => row.open_time_ms), [t + 60_000]);
});


test("fresh backup preserves readiness when primary remains connected but its trades are stale", async () => {
  const now = Date.now();
  const t = Math.floor((now - 23 * 60_000) / 60_000) * 60_000;
  const rows = Array.from({ length: 23 }, (_, i) => candle(t + i * 60_000));
  const stalePrimary = {
    ...healthy(now),
    last_accepted_trade_time_ms: now - 60_000
  };
  const env = environment(
    { health: stalePrimary, candles: rows },
    { health: healthy(now), candles: rows }
  );

  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const body = await response.json();

  assert.equal(response.status, 200);
  assert.equal(body.contiguous_closed_candles, 23);
  assert.equal(body.ready, true);
  assert.deepEqual(body.ready_sources, ["backup"]);
});

test("readiness stays blocked when both sources miss the same minute", async () => {
  const now = Date.now();
  const t = Math.floor((now - 25 * 60_000) / 60_000) * 60_000;
  const rows = Array.from({ length: 24 }, (_, i) => candle(t + i * 60_000))
    .filter((_, i) => i !== 11);
  const env = environment(
    { health: healthy(now), candles: rows },
    { health: healthy(now), candles: rows }
  );
  const response = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const body = await response.json();

  assert.equal(response.status, 200);
  assert.equal(body.contiguous_closed_candles, 12);
  assert.equal(body.ready, false);
  assert.equal(body.conflict_count, 0);
});

test("readiness exposes a source-local duplicate conflict while failing over to the clean stream", async () => {
  const now = Date.now();
  const t = Math.floor((now - 23 * 60_000) / 60_000) * 60_000;
  const primaryRows = Array.from({ length: 23 }, (_, i) => candle(t + i * 60_000));
  const backupRows = primaryRows.map((row) => ({ ...row, source_session: "backup-session" }));
  primaryRows.push({ ...primaryRows[10], close: primaryRows[10].close + 2 });

  const env = environment(
    { health: healthy(now), candles: primaryRows },
    { health: healthy(now), candles: backupRows }
  );
  const readinessResponse = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/readiness"
  ), env);
  const readiness = await readinessResponse.json();

  assert.equal(readiness.ready, true);
  assert.equal(readiness.contiguous_closed_candles, 23);
  assert.equal(readiness.conflict_count, 0);
  assert.equal(readiness.source_conflict_count, 1);

  const candlesResponse = await worker.fetch(new Request(
    "https://worker.test/v1/markets/BTC_USDT/candles?interval=1m&limit=100"
  ), env);
  const candles = await candlesResponse.json();
  assert.equal(candles.source_conflicts.length, 1);
  assert.equal(candles.source_conflicts[0].source, "primary");
  assert.equal(candles.candles[10].selected_source, "backup");
});

