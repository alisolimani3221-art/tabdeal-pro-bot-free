import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/worker.js';

test('rejects unknown paths and invalid candle parameters', async () => {
  assert.equal((await worker.fetch(new Request('https://worker.invalid/nope'), {})).status, 404);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=5m'), {})).status, 400);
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

test('public API rejects non-GET methods consistently', async () => {
  for (const path of ['/health', '/v1/markets/BTC_USDT/candles?interval=1m', '/v1/markets/BTC_USDT/readiness']) {
    const response = await worker.fetch(new Request('https://worker.invalid' + path, { method: 'POST' }), {});
    assert.equal(response.status, 405);
    assert.equal(response.headers.get('allow'), 'GET');
    assert.deepEqual(await response.json(), { error: 'method_not_allowed', allowed: ['GET'] });
  }
});
