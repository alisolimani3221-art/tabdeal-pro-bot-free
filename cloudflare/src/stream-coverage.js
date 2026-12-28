// Tracks observed upstream socket lifetimes. A minute is covered only when
// the union of active session intervals spans the entire minute; overlapping
// sessions are merged logically without changing candle data.
export function isMinuteCoveredBySessions(minuteStartMs, minuteEndMs, sessions) {
  if (!Number.isSafeInteger(minuteStartMs) || !Number.isSafeInteger(minuteEndMs) ||
      minuteEndMs <= minuteStartMs || !Array.isArray(sessions)) return false;
  const intervals = sessions
    .filter((session) => session && Number.isFinite(session.openedAtMs))
    .map((session) => ({
      start: session.openedAtMs,
      end: Number.isFinite(session.closedAtMs) ? session.closedAtMs : Infinity,
    }))
    .filter((interval) => interval.end > minuteStartMs && interval.start < minuteEndMs)
    .sort((a, b) => a.start - b.start);
  let coveredUntil = minuteStartMs;
  for (const interval of intervals) {
    if (interval.start > coveredUntil) return false;
    coveredUntil = Math.max(coveredUntil, interval.end);
    if (coveredUntil >= minuteEndMs) return true;
  }
  return false;
}
