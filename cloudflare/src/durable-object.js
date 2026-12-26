import { SYMBOL, INTERVAL_MS, parseTradeMessage, newCandle, applyTradeToCandle, contiguousTailCount, canCertifyCompleteMinute } from "./market.js";
import { diagnoseStream } from "./diagnostics.js";

const UPSTREAM_URL = "wss://api1.tabdeal.org/special_margin/broadcast/";
const BASE_BACKOFF_MS = 5_000;
const MAX_BACKOFF_MS = 5 * 60_000;
const REQUIRED_CANDLES = 23;
const MAX_LIMIT = 500;
const KEEPALIVE_ALARM_MS = 60_000;
const CONNECT_TIMEOUT_MS = 30_000;
const CONNECT_RECHECK_MS = 10_000;
const TRADE_VALIDATION_REASONS = new Set([
  "invalid_or_missing_symbol", "symbol_mismatch", "invalid_price_or_quantity",
  "invalid_timestamp", "stale_or_future_trade", "invalid_sequence"
]);

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

export function createBtcCandleDurableObjectClass(DurableObjectBase) {
  return class BtcCandleDurableObject extends DurableObjectBase {
  constructor(ctx, env) {
    super(ctx, env);
    this.ctx = ctx; this.env = env; this.sql = ctx.storage.sql;
    this.sql.exec(`CREATE TABLE IF NOT EXISTS candles (
      open_time_ms INTEGER PRIMARY KEY, open REAL NOT NULL, high REAL NOT NULL,
      low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL,
      first_trade_time_ms INTEGER NOT NULL, last_trade_time_ms INTEGER NOT NULL,
      source_session TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('complete'))
    )`);
    this.current = null; this.socket = null; this.connected = false; this.connecting = false; this.closing = false;
    this.manualRotation = false; this.failures = 0; this.lastAcceptedTradeMs = null;
    this.connectionAttemptStartedAtMs = null;
    this.lastError = null; this.connectionOpenedAtMs = null; this.sessionId = null;
    this.messageQueue = Promise.resolve();
    this.diagnosticsWrite = Promise.resolve();
    this.instanceId = crypto.randomUUID();
    this.instanceStartedAtMs = Date.now();
    this.instanceBootCount = 1;
    this.diagnostics = { last_open_time_ms: null, last_close_time_ms: null, last_close_code: null,
      last_close_reason: null, last_close_was_clean: null, last_disconnect_cause: null,
      last_alarm_time_ms: null, alarm_count: 0, last_session_id: null, last_message_time_ms: null, message_count: 0, invalid_message_count: 0, last_invalid_message_reason: null, trade_validation_rejection_count: 0,
      last_trade_validation_rejection_reason: null, diagnostics_persisted_at_ms: null,
      instance_id: this.instanceId, instance_started_at_ms: this.instanceStartedAtMs,
      instance_boot_count: 1, previous_instance_id: null, instance_restart_detected: false };
    this.restorePromise = Promise.all([ctx.storage.get("current_candle"), ctx.storage.get("socket_diagnostics"), ctx.storage.get("instance_metadata")]).then(async ([saved, diagnostics, previousInstance]) => {
      if (saved && typeof saved === "object") {
        this.current = { ...saved, partial: true, sequences: Array.isArray(saved.sequences) ? saved.sequences : [] };
        this.lastAcceptedTradeMs = Number.isSafeInteger(saved.last_trade_time_ms) ? saved.last_trade_time_ms : null;
      }
      if (diagnostics && typeof diagnostics === "object") this.diagnostics = { ...this.diagnostics, ...diagnostics };
      this.instanceBootCount = Number.isSafeInteger(previousInstance?.boot_count) ? previousInstance.boot_count + 1 : 1;
      this.diagnostics = { ...this.diagnostics,
        diagnostics_persisted_at_ms: Number.isSafeInteger(this.diagnostics.diagnostics_persisted_at_ms) ? this.diagnostics.diagnostics_persisted_at_ms : Date.now(),
        instance_id: this.instanceId,
        instance_started_at_ms: this.instanceStartedAtMs,
        instance_boot_count: this.instanceBootCount,
        previous_instance_id: previousInstance?.instance_id || null,
        instance_restart_detected: Boolean(previousInstance?.instance_id) };
      await ctx.storage.put("instance_metadata", { instance_id: this.instanceId,
        boot_count: this.instanceBootCount, started_at_ms: this.instanceStartedAtMs });
      await ctx.storage.put("socket_diagnostics", this.diagnostics);
    });
  }

  async fetch(request) {
    await this.restorePromise;
    // Any public read request also starts the upstream stream; do not wait for the next Cron tick.
    this.ensureConnected();
    const url = new URL(request.url);
    if (url.pathname === "/tick") { this.ensureConnected(); return json({ ok: true, state: this.connected ? "connected" : this.connecting ? "connecting" : "reconnecting" }); }
    if (url.pathname === "/health") return json(this.health());
    if (url.pathname === "/diagnostics") { const health = this.health(); return json({ ...health, diagnosis: diagnoseStream(health) }); }
    if (url.pathname === "/readiness") return json(this.readiness());
    if (url.pathname === "/candles") {
      const limit = Math.max(1, Math.min(MAX_LIMIT, Number(url.searchParams.get("limit") || 100)));
      const rows = this.sql.exec(`SELECT open_time_ms, open, high, low, close, volume,
        first_trade_time_ms, last_trade_time_ms, source_session, status
        FROM candles ORDER BY open_time_ms DESC LIMIT ?`, limit).toArray();
      return json({ symbol: SYMBOL, interval: "1m", ordering: "ascending",
        candles: rows.reverse(), ...this.liveFields() });
    }
    return json({ error: "not_found" }, 404);
  }

  health() {
    return { service: "tabdeal-btc-candle-ingest", mode: "read_only", trading_enabled: false,
      symbol: SYMBOL, upstream: this.connected ? "connected" : this.connecting ? "connecting" : "disconnected",
      last_accepted_trade_time_ms: this.lastAcceptedTradeMs, last_error: this.lastError,
      reconnect_failures: this.failures, current_candle_partial: this.current ? Boolean(this.current.partial) : null,
      socket_diagnostics: { ...this.diagnostics },
      diagnostics_snapshot_age_ms: Number.isSafeInteger(this.diagnostics.diagnostics_persisted_at_ms) ? Math.max(0, Date.now() - this.diagnostics.diagnostics_persisted_at_ms) : null,
      server_time_ms: Date.now() };
  }

  liveFields() {
    const current = this.current;
    return {
      forming_candle: current ? {
        open_time_ms: current.open_time_ms,
        open: current.open, high: current.high, low: current.low,
        close: current.close, volume: current.volume,
        first_trade_time_ms: current.first_trade_time_ms,
        last_trade_time_ms: current.last_trade_time_ms,
        partial: Boolean(current.partial),
        source_session: current.source_session || null,
      } : null,
      last_price: current && Number.isFinite(current.close) ? current.close : null,
      last_trade_time_ms: this.lastAcceptedTradeMs,
      upstream_connected: this.connected,
      server_time_ms: Date.now(),
    };
  }

  readiness() {
    const rows = this.sql.exec("SELECT open_time_ms FROM candles ORDER BY open_time_ms DESC LIMIT 23").toArray().reverse();
    const contiguous = contiguousTailCount(rows);
    return { symbol: SYMBOL, interval: "1m", required_closed_candles: REQUIRED_CANDLES,
      contiguous_closed_candles: contiguous,
      ready: contiguous >= REQUIRED_CANDLES && this.connected && Boolean(this.current) && !this.current.partial && Number.isSafeInteger(this.lastAcceptedTradeMs) && Date.now() - this.lastAcceptedTradeMs <= 30_000,
      upstream_connected: this.connected, last_accepted_trade_time_ms: this.lastAcceptedTradeMs, current_candle_partial: this.current ? Boolean(this.current.partial) : null,
      ...this.liveFields(),
      last_closed_open_time_ms: rows.length ? rows[rows.length - 1].open_time_ms : null };
  }

  ensureConnected() {
    if (this.connected || this.connecting || this.closing) return;
    this.connecting = true; this.manualRotation = false;
    try {
      const socket = new WebSocket(UPSTREAM_URL); this.socket = socket;
      this.connectionAttemptStartedAtMs = Date.now();
      this.ctx.storage.setAlarm(this.connectionAttemptStartedAtMs + CONNECT_TIMEOUT_MS);
      socket.addEventListener("open", () => {
        if (this.socket !== socket) { socket.close(1000, "superseded_socket"); return; }
        this.connected = true; this.connecting = false; this.connectionAttemptStartedAtMs = null; this.failures = 0; this.lastError = null; this.connectionOpenedAtMs = Date.now();
        const previousSessionId = this.diagnostics.last_session_id;
        const previousOpen = this.diagnostics.last_open_time_ms;
        const previousClose = this.diagnostics.last_close_time_ms;
        const previousSessionMissingClose = Boolean(previousSessionId && previousOpen && (!previousClose || previousClose < previousOpen));
        this.sessionId = crypto.randomUUID();
        this.saveDiagnostics({ last_open_time_ms: this.connectionOpenedAtMs, last_session_id: this.sessionId,
          last_session_instance_id: this.instanceId,
          previous_session_id: previousSessionId || null,
          previous_session_missing_close: previousSessionMissingClose,
          last_disconnect_cause: null });
        this.ctx.storage.setAlarm(Date.now() + KEEPALIVE_ALARM_MS);
        try { socket.send(SYMBOL); } catch { this.lastError = "subscribe_send_failed"; socket.close(1011, "subscribe failed"); return; }
      });
      socket.addEventListener("message", (event) => this.queueSocketMessage(socket, event.data));
      socket.addEventListener("error", () => {
        if (this.socket === socket) {
          this.lastError = "upstream_websocket_error";
          this.saveDiagnostics({ last_disconnect_cause: "websocket_error" });
        }
      });
      socket.addEventListener("close", (event) => {
        const closing = this.handleSocketClose(socket, event);
        if (typeof this.ctx.waitUntil === "function") this.ctx.waitUntil(closing);
        else closing.catch(() => { this.lastError = "socket_close_cleanup_failed"; });
      });
    } catch (error) {
      this.connecting = false; this.connectionAttemptStartedAtMs = null; this.lastError = `websocket_constructor:${error?.name || "Error"}`;
      this.saveDiagnostics({ last_disconnect_cause: "websocket_constructor_error" });
      this.scheduleReconnect();
    }
  }

  queueSocketMessage(socket, data) {
    // Re-check ownership when the queued callback runs, not only when the event arrives.
    this.messageQueue = this.messageQueue.then(() => {
      if (this.socket !== socket) return;
      const receivedAt = Date.now();
      this.diagnostics.last_message_time_ms = receivedAt;
      this.diagnostics.message_count += 1;
      // Persist counters at a bounded cadence; rejected payloads are persisted immediately.
      if (!Number.isSafeInteger(this.diagnostics.diagnostics_persisted_at_ms) || receivedAt - this.diagnostics.diagnostics_persisted_at_ms >= 10_000) {
        this.saveDiagnostics({ diagnostics_persisted_at_ms: receivedAt });
      }
      return this.onMessage(data);
    }).catch(() => { this.lastError = "trade_persist_failed"; });
  }

  saveDiagnostics(patch) {
    this.diagnostics = { ...this.diagnostics, ...patch };
    const snapshot = { ...this.diagnostics };
    this.diagnosticsWrite = this.diagnosticsWrite.then(() => this.ctx.storage.put("socket_diagnostics", snapshot)).catch(() => {
      this.lastError = "diagnostics_persist_failed";
    });
    return this.diagnosticsWrite;
  }

  async handleSocketClose(socket, event = {}) {
    // Invalidate ownership immediately so queued callbacks from this closed
    // socket cannot accept more trades while cleanup is in progress.
    if (this.socket !== socket) return;
    this.socket = null;
    this.connected = false;
    this.connecting = false;
    this.connectionAttemptStartedAtMs = null;
    this.closing = true;

    // Prevent a public read from opening a replacement socket while the old
    // socket's queued messages and partial-candle persistence are draining.
    try {
      await this.messageQueue;
      await this.saveDiagnostics({
        last_close_time_ms: Date.now(),
        last_close_code: Number.isInteger(event.code) ? event.code : null,
        last_close_reason: typeof event.reason === "string" ? event.reason.slice(0, 160) : null,
        last_close_was_clean: typeof event.wasClean === "boolean" ? event.wasClean : null,
        last_disconnect_cause: this.manualRotation ? "manual_rotation" : "upstream_close"
      });
      if (this.current) {
        this.current.partial = true;
        await this.ctx.storage.put("current_candle", this.current);
      }
    } catch {
      this.lastError = "socket_close_cleanup_failed";
    } finally {
      this.closing = false;
    }
    if (!this.manualRotation) this.scheduleReconnect();
  }

  scheduleReconnect() {
    this.failures = Math.min(this.failures + 1, 10);
    const base = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * (2 ** (this.failures - 1)));
    const jitter = Math.floor(Math.random() * Math.min(5_000, base / 4));
    this.ctx.storage.setAlarm(Date.now() + base + jitter);
  }

  async alarm() {
    await this.restorePromise;
    const now = Date.now();
    this.saveDiagnostics({ last_alarm_time_ms: now, alarm_count: this.diagnostics.alarm_count + 1 });
    if (this.connecting) {
      const attemptAge = Number.isSafeInteger(this.connectionAttemptStartedAtMs)
        ? now - this.connectionAttemptStartedAtMs : Infinity;
      if (this.socket && attemptAge < CONNECT_TIMEOUT_MS) {
        this.ctx.storage.setAlarm(now + CONNECT_RECHECK_MS);
        return;
      }
      const timedOutSocket = this.socket;
      this.socket = null;
      this.connecting = false;
      this.connected = false;
      this.connectionAttemptStartedAtMs = null;
      this.lastError = "upstream_connect_timeout";
      try { timedOutSocket?.close(1011, "connect_timeout"); } catch {}
      await this.saveDiagnostics({ last_disconnect_cause: "websocket_connect_timeout" });
      this.scheduleReconnect();
      return;
    }
    if (this.connected && this.socket) {
      const tradeAge = Number.isSafeInteger(this.lastAcceptedTradeMs) ? Date.now() - this.lastAcceptedTradeMs : Infinity;
      if (tradeAge <= 30_000) {
        // Standard outbound WebSockets do not hibernate. A one-minute durable alarm
        // wakes the object before Cloudflare's 70-140s idle eviction window.
        this.ctx.storage.setAlarm(Date.now() + KEEPALIVE_ALARM_MS);
        return;
      }
      this.lastError = "upstream_trade_timeout";
      const staleSocket = this.socket;
      this.socket = null;
      this.connected = false;
      this.connecting = false;
      this.connectionAttemptStartedAtMs = null;
      // Match the close-event cleanup barrier: do not persist a partial candle
      // while a message that already passed socket ownership is still mutating it.
      // Also block a public read from opening a replacement socket mid-cleanup.
      this.closing = true;
      try {
        await this.messageQueue;
        await this.saveDiagnostics({ last_disconnect_cause: "keepalive_trade_timeout" });
        if (this.current) {
          this.current.partial = true;
          await this.ctx.storage.put("current_candle", this.current);
        }
      } catch {
        this.lastError = "stale_socket_cleanup_failed";
      } finally {
        this.closing = false;
      }
      try { staleSocket.close(1011, "stale_upstream"); } catch {}
      this.scheduleReconnect();
      return;
    }
    this.ensureConnected();
  }

  async onMessage(data, now = Date.now()) {
    if (typeof data !== "string") return;
    const trade = parseTradeMessage(data, { now });
    if (!trade.ok) {
      this.diagnostics.invalid_message_count += 1;
      this.diagnostics.last_invalid_message_reason = trade.reason;
      if (TRADE_VALIDATION_REASONS.has(trade.reason)) {
        this.diagnostics.trade_validation_rejection_count = (this.diagnostics.trade_validation_rejection_count || 0) + 1;
        this.diagnostics.last_trade_validation_rejection_reason = trade.reason;
      }
      await this.saveDiagnostics({ diagnostics_persisted_at_ms: now, last_message_time_ms: this.diagnostics.last_message_time_ms });
      return;
    }
    const bucket = Math.floor(trade.timestamp_ms / INTERVAL_MS) * INTERVAL_MS;
    if (!this.current) {
      this.current = { ...newCandle(trade, true), source_session: this.sessionId };
      await this.ctx.storage.put("current_candle", this.current);
      this.lastAcceptedTradeMs = trade.timestamp_ms; return;
    }
    if (bucket < this.current.open_time_ms) {
      // A valid trade can arrive up to 30 seconds late and belong to the
      // immediately previous minute. Correct an already-certified row rather
      // than silently losing its volume/OHLC; never invent a missing candle.
      const rows = this.sql.exec(
        "SELECT open_time_ms, open, high, low, close, volume, first_trade_time_ms, last_trade_time_ms, source_session FROM candles WHERE open_time_ms = ?",
        bucket
      ).toArray();
      const stored = rows[0];
      if (!stored) return;
      const corrected = { ...stored, partial: false, sequences: [] };
      applyTradeToCandle(corrected, trade);
      this.sql.exec(
        "UPDATE candles SET open = ?, high = ?, low = ?, close = ?, volume = ?, first_trade_time_ms = ?, last_trade_time_ms = ? WHERE open_time_ms = ?",
        corrected.open, corrected.high, corrected.low, corrected.close, corrected.volume,
        corrected.first_trade_time_ms, corrected.last_trade_time_ms, bucket
      );
      this.lastAcceptedTradeMs = Math.max(this.lastAcceptedTradeMs || 0, trade.timestamp_ms);
      return;
    }
    if (bucket === this.current.open_time_ms) {
      const result = applyTradeToCandle(this.current, trade); if (!result.accepted) return;
    } else {
      const previous = this.current;
      const nextMinuteCanBeComplete = canCertifyCompleteMinute(previous, bucket, this.connectionOpenedAtMs);
      if (bucket === previous.open_time_ms + INTERVAL_MS) { if (!previous.partial) this.persistComplete(previous); }
      else this.lastError = "market_data_gap_detected";
      this.current = { ...newCandle(trade, !nextMinuteCanBeComplete), source_session: this.sessionId };
    }
    this.lastAcceptedTradeMs = Math.max(this.lastAcceptedTradeMs || 0, trade.timestamp_ms);
    await this.ctx.storage.put("current_candle", this.current);
  }

  persistComplete(candle) {
    this.sql.exec(`INSERT OR REPLACE INTO candles
      (open_time_ms, open, high, low, close, volume, first_trade_time_ms,
       last_trade_time_ms, source_session, status)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'complete')`, candle.open_time_ms, candle.open,
      candle.high, candle.low, candle.close, candle.volume, candle.first_trade_time_ms,
      candle.last_trade_time_ms, candle.source_session || this.sessionId || "unknown");
    this.sql.exec("DELETE FROM candles WHERE open_time_ms < ?", Date.now() - 30 * 24 * 60 * 60_000);
  }
}
}
