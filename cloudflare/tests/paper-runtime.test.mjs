import test from "node:test";
import assert from "node:assert/strict";
import { buildPaperCandidate, isServerPaperSnapshotReady } from "../src/paper-runtime.js";

function snapshot() {
  const start = 1_798_270_200_000;
  const candles = Array.from({length:23},(_,i)=>({
    open_time_ms:start+i*60_000, open:100, high:101, low:99, close:100,
    volume:2, status:"complete"
  }));
  const formingOpen = start+23*60_000;
  const first = formingOpen+1000, last = formingOpen+2000;
  return {symbol:"BTC_USDT",interval:"1m",upstream_connected:true,
    candles,contiguous_closed_candles:23,
    forming_candle:{open_time_ms:formingOpen,open:100,high:101,low:99,close:100,
      volume:1,first_trade_time_ms:first,last_trade_time_ms:last,partial:false},
    last_trade_time_ms:last,server_time_ms:last+1000};
}

test("paper runtime accepts only fresh contiguous server snapshots",()=>{
  const data=snapshot();
  assert.equal(isServerPaperSnapshotReady(data,data.server_time_ms),true);
  const candidate=buildPaperCandidate(data,100.25,data.server_time_ms);
  assert.equal(candidate.symbol,"BTC_USDT");
  assert.equal(candidate.closed_candles,23);
  assert.equal(candidate.signal_price,100);
  assert.equal(candidate.price,100.25);
  assert.equal(candidate.candle_high,100.25);
  const oldGap = snapshot();
  const firstOpen = oldGap.candles[0].open_time_ms;
  oldGap.candles.unshift(
    {open_time_ms:firstOpen-180_000,open:100,high:101,low:99,close:100,volume:1},
    {open_time_ms:firstOpen-120_000,open:100,high:101,low:99,close:100,volume:1}
  );
  assert.equal(isServerPaperSnapshotReady(oldGap,oldGap.server_time_ms),true,
    "historical gaps outside the latest 23 closed candles must not block recovery");
});

test("paper runtime fails closed for stale, partial, gapped or misaligned snapshots",()=>{
  const stale=snapshot(); stale.server_time_ms=stale.last_trade_time_ms+31_000;
  assert.equal(isServerPaperSnapshotReady(stale,stale.server_time_ms),false);
  const partial=snapshot(); partial.forming_candle.partial=true;
  assert.equal(isServerPaperSnapshotReady(partial,partial.server_time_ms),true,
    "a partially observed forming candle is safe when it is adjacent and excluded from analysis");
  const gap=snapshot(); gap.candles[10].open_time_ms+=60_000;
  assert.equal(isServerPaperSnapshotReady(gap,gap.server_time_ms),false);
  const misaligned=snapshot(); misaligned.forming_candle.open_time_ms+=60_000;
  assert.equal(isServerPaperSnapshotReady(misaligned,misaligned.server_time_ms),false);
  assert.equal(buildPaperCandidate(stale,100),null);
});
