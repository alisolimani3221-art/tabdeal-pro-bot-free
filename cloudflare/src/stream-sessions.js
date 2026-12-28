import { isMinuteCoveredBySessions } from "./stream-coverage.js";

// Durable-Object-local session ledger. Socket callbacks must pass their own
// sessionId; closing one session never closes another session's coverage.
export class StreamSessionTracker {
  constructor(saved = []) {
    this.sessions = Array.isArray(saved)
      ? saved.filter((s) => s && typeof s.id === "string" &&
          Number.isSafeInteger(s.openedAtMs) &&
          (s.closedAtMs === null || Number.isSafeInteger(s.closedAtMs)))
          .map((s) => ({ ...s }))
      : [];
    // A DO reconstruction destroys its old sockets. Any session left open in
    // persisted state is closed at reconstruction time, never extended.
    const now = Date.now();
    for (const session of this.sessions) {
      if (session.closedAtMs === null) session.closedAtMs = now;
    }
  }

  open(id, atMs) {
    if (typeof id !== "string" || !id || !Number.isSafeInteger(atMs)) return false;
    const existing = this.sessions.find((s) => s.id === id);
    if (existing) return false;
    this.sessions.push({ id, openedAtMs: atMs, closedAtMs: null });
    this.prune(atMs - 10 * 60_000);
    return true;
  }

  close(id, atMs) {
    if (typeof id !== "string" || !Number.isSafeInteger(atMs)) return false;
    const session = this.sessions.find((s) => s.id === id);
    if (!session || session.closedAtMs !== null || atMs < session.openedAtMs) return false;
    session.closedAtMs = atMs;
    return true;
  }

  isActive(id) {
    return this.sessions.some((s) => s.id === id && s.closedAtMs === null);
  }

  get activeCount() {
    return this.sessions.reduce((n, s) => n + (s.closedAtMs === null ? 1 : 0), 0);
  }

  coversMinute(minuteStartMs, minuteEndMs) {
    return isMinuteCoveredBySessions(minuteStartMs, minuteEndMs, this.sessions);
  }

  snapshot() {
    return this.sessions.map((s) => ({ ...s }));
  }

  prune(beforeMs) {
    this.sessions = this.sessions.filter((s) =>
      s.closedAtMs === null || s.closedAtMs >= beforeMs);
  }
}
