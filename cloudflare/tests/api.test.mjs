import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/index.js';
test('rejects unknown paths and invalid candle parameters', async () => {
  assert.equal((await worker.fetch(new Request('https://worker.invalid/nope'), {})).status, 404);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=5m'), {})).status, 400);
  assert.equal((await worker.fetch(new Request('https://worker.invalid/v1/markets/BTC_USDT/candles?interval=1m&limit=9999'), {})).status, 400);
});
