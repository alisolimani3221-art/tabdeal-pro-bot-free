import test from 'node:test';
import assert from 'node:assert/strict';
import { parseTradeMessage, newCandle, applyTradeToCandle, contiguousTailCount, canCertifyCompleteMinute, INTERVAL_MS } from '../src/market.js';
const now = 1_800_000_000_000;
const message = (patch = {}) => JSON.stringify({ trade: { symbol: 'BTC_USDT', price: '90000', amount: '0.01', updated: now, ...patch } });
test('accepts a fresh validated BTC_USDT trade', () => { const p = parseTradeMessage(message(), { now }); assert.equal(p.ok, true); assert.equal(p.price, 90000); assert.equal(p.quantity, 0.01); assert.equal(p.timestamp_ms, now); });
test('rejects wrong symbols, malformed envelopes, booleans and stale trades', () => { assert.equal(parseTradeMessage(message({ symbol: 'ETH_USDT' }), { now }).reason, 'symbol_mismatch'); assert.equal(parseTradeMessage('{"trade":[]}', { now }).reason, 'missing_trade_object'); assert.equal(parseTradeMessage(message({ price: true }), { now }).reason, 'invalid_price_or_quantity'); assert.equal(parseTradeMessage(message({ updated: now - 31_000 }), { now }).reason, 'stale_or_future_trade'); });
test('requires timezone on ISO timestamp', () => { assert.equal(parseTradeMessage(message({ updated: '2026-12-25T10:00:00' }), { now }).reason, 'invalid_timestamp'); });
test('aggregates OHLCV and accepts reused sequence when trade payload differs', () => {
  const first = { timestamp_ms: now, price: 100, quantity: 2, sequence: 10 };
  const c = newCandle(first, false);
  assert.equal(applyTradeToCandle(c, { timestamp_ms: now + 5_000, price: 110, quantity: 3, sequence: 11 }).accepted, true);
  assert.equal(applyTradeToCandle(c, { timestamp_ms: now + 2_000, price: 90, quantity: 1, sequence: 12 }).accepted, true);
  assert.equal(c.open, 100); assert.equal(c.high, 110); assert.equal(c.low, 90);
  assert.equal(c.close, 110); assert.equal(c.volume, 6);
  // The upstream sequence is reused for a different trade in the same minute.
  assert.equal(applyTradeToCandle(c, { timestamp_ms: now + 8_000, price: 120, quantity: 1, sequence: 11 }).accepted, true);
  assert.equal(c.close, 120); assert.equal(c.volume, 7);
  const duplicate = { timestamp_ms: now + 8_000, price: 120, quantity: 1, sequence: 11 };
  assert.equal(applyTradeToCandle(c, duplicate).reason, 'duplicate_event_signature');
});
test('contiguous readiness stops at a missing minute', () => { const rows = [0,1,2,4,5].map(i => ({ open_time_ms: now + i * INTERVAL_MS })); assert.equal(contiguousTailCount(rows), 2); });

test('does not certify a minute when reconnect happens after its start', () => {
  const previous = { open_time_ms: now - INTERVAL_MS, partial: true };
  assert.equal(canCertifyCompleteMinute(previous, now, now + 20_000), false);
});
test('certifies the next minute only when the stream was open before its boundary', () => {
  const previous = { open_time_ms: now - INTERVAL_MS, partial: true };
  assert.equal(canCertifyCompleteMinute(previous, now, now - 20_000), true);
  assert.equal(canCertifyCompleteMinute(previous, now + 2 * INTERVAL_MS, now - 20_000), false);
});
