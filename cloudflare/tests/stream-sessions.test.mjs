import test from "node:test";
import assert from "node:assert/strict";
import { StreamSessionTracker } from "../src/stream-sessions.js";

const start = 1_800_000_000_000;
const end = start + 60_000;

test("overlapping socket sessions preserve minute coverage when one rotates", () => {
  const ledger = new StreamSessionTracker();
  ledger.open("A", start - 5_000);
  ledger.open("B", start + 30_000);
  ledger.close("A", start + 35_000);
  assert.equal(ledger.activeCount, 1);
  assert.equal(ledger.coversMinute(start, end), true);
  ledger.close("B", end + 5_000);
  assert.equal(ledger.activeCount, 0);
  assert.equal(ledger.coversMinute(start, end), true);
});

test("one socket closing does not close the other socket session", () => {
  const ledger = new StreamSessionTracker();
  ledger.open("A", start - 10_000);
  ledger.open("B", start + 10_000);
  ledger.close("A", start + 20_000);
  assert.equal(ledger.isActive("B"), true);
  assert.equal(ledger.activeCount, 1);
});

test("both sockets disconnected with a gap cannot certify the minute", () => {
  const ledger = new StreamSessionTracker();
  ledger.open("A", start - 1_000);
  ledger.close("A", start + 25_000);
  ledger.open("B", start + 26_000);
  ledger.close("B", end + 1_000);
  assert.equal(ledger.coversMinute(start, end), false);
});

test("a reconstructed object fails closed for persisted live sessions", () => {
  const opened = Date.now() - 60_000;
  const ledger = new StreamSessionTracker([{ id: "old", openedAtMs: opened, closedAtMs: null }]);
  assert.equal(ledger.activeCount, 0);
  assert.equal(ledger.snapshot()[0].closedAtMs, opened);
  assert.equal(ledger.coversMinute(opened, opened + 60_000), false);
});

test("duplicate session IDs and invalid lifecycle times are rejected", () => {
  const ledger = new StreamSessionTracker();
  assert.equal(ledger.open("A", start), true);
  assert.equal(ledger.open("A", start + 1), false);
  assert.equal(ledger.close("A", start - 1), false);
  assert.equal(ledger.close("missing", end), false);
});
