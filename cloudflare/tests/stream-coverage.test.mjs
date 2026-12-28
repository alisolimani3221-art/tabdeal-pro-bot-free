import test from 'node:test';
import assert from 'node:assert/strict';
import { isMinuteCoveredBySessions } from '../src/stream-coverage.js';

const minute = 1_800_000_000_000;
const end = minute + 60_000;

test('one session covering the whole minute certifies coverage', () => {
  assert.equal(isMinuteCoveredBySessions(minute, end, [
    { openedAtMs: minute - 1_000, closedAtMs: end + 1_000 },
  ]), true);
});

test('overlapping sessions cover a minute across an orderly rotation', () => {
  assert.equal(isMinuteCoveredBySessions(minute, end, [
    { openedAtMs: minute - 5_000, closedAtMs: minute + 35_000 },
    { openedAtMs: minute + 30_000, closedAtMs: end + 5_000 },
  ]), true);
});

test('a gap between sessions never certifies a complete minute', () => {
  assert.equal(isMinuteCoveredBySessions(minute, end, [
    { openedAtMs: minute - 1_000, closedAtMs: minute + 29_000 },
    { openedAtMs: minute + 31_000, closedAtMs: end + 1_000 },
  ]), false);
});

test('a session beginning after the minute starts cannot certify that minute', () => {
  assert.equal(isMinuteCoveredBySessions(minute, end, [
    { openedAtMs: minute + 1, closedAtMs: end + 1_000 },
  ]), false);
});

test('two disconnected sessions cannot certify a minute', () => {
  assert.equal(isMinuteCoveredBySessions(minute, end, [
    { openedAtMs: minute - 5_000, closedAtMs: minute + 20_000 },
    { openedAtMs: minute + 25_000, closedAtMs: end + 1_000 },
  ]), false);
});

test('invalid inputs fail closed', () => {
  assert.equal(isMinuteCoveredBySessions(minute, end, null), false);
  assert.equal(isMinuteCoveredBySessions(end, minute, []), false);
});
