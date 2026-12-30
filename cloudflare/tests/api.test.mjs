import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/worker.js';

test('rejects unknown paths and invalid candle parameters', async () => {
  assert.equal((await worker.fetch(new Request('https://worker.invalid/nope'), {})).status, 404);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=5m'), {})).status, 400);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/snapshot?interval=5m'), {})).status, 400);
  const snapshotForwarded = [];
  let nonAdjacent = false;
  let threeRowsNotClosed = false;
  let invalidLatestOhlcv = false;
  const snapshotEnv = { BTC_CANDLES: {
    idFromName: (name) => name,
    get: () => ({ fetch: async (url) => {
      snapshotForwarded.push(url);
      const wallClockNow = Date.now();
      const bucket = wallClockNow - (wallClockNow % 60000);
      // Pin the synthetic server clock to the middle of the minute so the
      // forming-candle adjacency test cannot race a real minute boundary.
      const now = bucket + 30000;
      const candles = Array.from({ length: 23 }, (_, i) => ({
        open_time_ms: bucket - (nonAdjacent ? 24 - i : 23 - i) * 60000,
        open: 100, high: 102, low: 99, close: 101, volume: 1,
      }));
      if (threeRowsNotClosed) {
        for (let i = 20; i < 23; i++) candles[i].open_time_ms = bucket + (i - 20) * 60000;
      }
      if (invalidLatestOhlcv) candles[22].high = candles[22].low - 1;
      const firstTrade = Math.max(bucket + 1, now - 2000);
      const lastTrade = Math.max(firstTrade + 1, now - 1000);
      const forming = {
        open_time_ms: bucket, open: 101, high: 102, low: 100, close: 101,
        volume: 1, first_trade_time_ms: firstTrade,
        last_trade_time_ms: lastTrade, partial: false,
      };
      return new Response(JSON.stringify({
        symbol: 'BTC_USDT', interval: '1m', candles,
        forming_candle: forming, last_price: 101,
        last_trade_time_ms: lastTrade,
        upstream_connected: true, server_time_ms: now,
      }), { headers: { 'content-type': 'application/json' } });
    } }),
  } };
  const snapshot = await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/snapshot?interval=1m&limit=500'), snapshotEnv);
  assert.equal(snapshot.status, 200);
  assert.deepEqual(snapshotForwarded, ['https://do.internal/candles?limit=500']);
  const snapshotPayload = await snapshot.json();
  assert.equal(snapshotPayload.required_closed_candles, 23);
  assert.equal(snapshotPayload.raw_candle_count, 23);
  assert.equal(snapshotPayload.validated_closed_candle_count, 23);
  assert.equal(snapshotPayload.contiguous_closed_candles, 23);
  assert.equal(snapshotPayload.ready, true);
  assert.deepEqual(snapshotPayload.readiness_blockers, []);
  assert.deepEqual(snapshotPayload.forming_blockers, []);
  assert.equal(snapshotPayload.server_current_bucket_ms, snapshotPayload.server_time_ms - (snapshotPayload.server_time_ms % 60000));
  assert.equal(snapshotPayload.ordering_violations, 0);
  nonAdjacent = true;
  const gapResponse = await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/snapshot?interval=1m&limit=500'), snapshotEnv);
  const gapPayload = await gapResponse.json();
  assert.equal(gapPayload.contiguous_closed_candles, 23);
  assert.equal(gapPayload.ready, false, 'forming candle must adjoin the newest closed candle');

  nonAdjacent = false;
  threeRowsNotClosed = true;
  const futureResponse = await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/snapshot?interval=1m&limit=500'), snapshotEnv);
  const futurePayload = await futureResponse.json();
  assert.equal(futurePayload.raw_candle_count, 23);
  assert.equal(futurePayload.validated_closed_candle_count, 20);
  assert.equal(futurePayload.contiguous_closed_candles, 20);
  assert.equal(futurePayload.excluded_current_or_future_candles, 3);
  assert.ok(futurePayload.rejected_candle_samples.some(item => item.reason === 'current_or_future_bucket'));
  assert.ok(futurePayload.readiness_blockers.includes('insufficient_contiguous_closed_candles'));
  assert.equal(futurePayload.ready, false, 'current/future buckets must not inflate closed-candle readiness');

  threeRowsNotClosed = false;
  invalidLatestOhlcv = true;
  const malformedResponse = await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/snapshot?interval=1m&limit=500'), snapshotEnv);
  const malformedPayload = await malformedResponse.json();
  assert.equal(malformedPayload.validated_closed_candle_count, 22);
  assert.equal(malformedPayload.invalid_ohlcv_candles, 1);
  assert.ok(malformedPayload.rejected_candle_samples.some(item => item.reason === 'invalid_ohlcv'));
  assert.equal(malformedPayload.contiguous_closed_candles, 22);
  assert.equal(malformedPayload.ready, false, 'invalid OHLCV rows must not count toward readiness');
  assert.ok(malformedPayload.readiness_blockers.includes('insufficient_contiguous_closed_candles'));
  assert.ok(malformedPayload.forming_blockers.includes('forming_not_adjacent_to_last_closed'), 'removing the newest malformed closed candle must expose the forming-candle gap');

  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/snapshot?interval=1m&limit=501'), {})).status, 400);
  const forwarded = [];
  const env = { BTC_CANDLES: {
    idFromName: (name) => name,
    get: () => ({ fetch: async (url) => { forwarded.push(url); return new Response('[]'); } }),
  } };
  const valid = await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=1m&limit=100'), env);
  assert.equal(valid.status, 200);
  assert.deepEqual(forwarded, ['https://do.internal/candles?limit=100']);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=1m&limit=9999'), {})).status, 400);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=1m&limit=abc'), {})).status, 400);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=1m&limit=0'), {})).status, 400);
});

test('diagnostics are served from the stable health route for a live DO instance', async () => {
  const forwarded = [];
  const health = {
    service: 'tabdeal-btc-candle-ingest',
    mode: 'read_only',
    trading_enabled: false,
    symbol: 'BTC_USDT',
    upstream: 'connected',
    last_accepted_trade_time_ms: Date.now() - 1000,
    last_error: null,
    reconnect_failures: 0,
    current_candle_partial: false,
    socket_diagnostics: {},
    server_time_ms: Date.now(),
  };
  const env = { BTC_CANDLES: {
    idFromName: (name) => name,
    get: () => ({ fetch: async (url) => {
      forwarded.push(url);
      return new Response(JSON.stringify(health), { headers: { 'content-type': 'application/json' } });
    } }),
  } };
  const response = await worker.fetch(new Request('https://worker.invalid/diagnostics'), env);
  assert.equal(response.status, 200);
  assert.deepEqual(forwarded, ['https://do.internal/health']);
  const result = await response.json();
  assert.equal(result.diagnosis.code, 'stream_healthy');
  assert.equal(result.trading_enabled, false);
});

test('public API rejects non-GET methods consistently', async () => {
  for (const path of ['/health', '/paper/state', '/diagnostics', '/v1/markets/BTC_USDT/candles?interval=1m', '/v1/markets/BTC_USDT/readiness', '/v1/markets/BTC_USDT/snapshot?interval=1m']) {
    const response = await worker.fetch(new Request('https://worker.invalid' + path, { method: 'POST' }), {});
    assert.equal(response.status, 405);
    assert.equal(response.headers.get('allow'), 'GET');
    assert.deepEqual(await response.json(), { error: 'method_not_allowed', allowed: ['GET'] });
  }
});

test('paper state endpoint is a read-only proxy to the Durable Object', async () => {
  const forwarded = [];
  const status = { engine:"server_paper_v1", available:true, paper_only:true, live_orders_enabled:false, cash_usdt:8 };
  const env = { BTC_CANDLES: {
    idFromName: (name) => name,
    get: () => ({ fetch: async (url) => {
      forwarded.push(url);
      return new Response(JSON.stringify(status), { headers:{'content-type':'application/json'} });
    } }),
  } };
  const response = await worker.fetch(new Request('https://worker.invalid/paper/state'), env);
  assert.equal(response.status, 200);
  assert.deepEqual(forwarded, ['https://do.internal/paper/state']);
  assert.deepEqual(await response.json(), status);
});
