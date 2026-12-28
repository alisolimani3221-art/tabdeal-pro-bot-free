import { SYMBOL, INTERVAL_MS, parseTradeMessage, newCandle, applyTradeToCandle, contiguousTailCount, canCertifyCompleteMinute } from "./market.js";
import { diagnoseStream } from "./diagnostics.js";
import { PaperTradingEngine } from "./paper-engine.js";
import { buildPaperCandidate, isServerPaperSnapshotReady } from "./paper-runtime.js";
import { StreamSessionTracker } from "./stream-sessions.js";

const UPSTREAM_URL = "wss://api1.tabdeal.org/special_margin/broadcast/";
const BASE_BACKOFF_MS = 5_000;
const MAX_BACKOFF_MS = 5 * 60_000;
const REQUIRED_CANDLES = 23;
const MAX_LIMIT = 500;
// Check the upstream stream three times per minute so silent sessions are
// replaced quickly, limiting the amount of candle history lost on reconnect.
const KEEPALIVE_ALARM_MS = 20_000;
const PAPER_SCAN_INTERVAL_MS = 5_000;

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

export function createBtcCandleDurableObjectClass(DurableObjectBase) {
  return class BtcCandleDurableObject extends DurableObjectBase {
  constructor(ctx, env) {
    super(ctx, env);
    this.ctx = ctx; this.env = env; this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS paper_engine_state (id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL, updated_at_ms INTEGER NOT NULL)");
    this.sql.exec(`CREATE TABLE IF NOT EXISTS candles (
      open_time_ms INTEGER PRIMARY KEY, open REAL NOT NULL, high REAL NOT NULL,
      low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL,
      first_trade_time_ms INTEGER NOT NULL, last_trade_time_ms INTEGER NOT NULL,
      source_session TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('complete'))
    )`);
    this.current = null; this.socket = null; this.connected = false; this.connecting = false;
    this.backupSocket = null; this.backupConnected = false; this.backupSessionId = null;
    this.backupOpenedAtMs = null; this.backupLastTradeMs = null; this.backupConnectStartedAtMs = null;
    this.backupFailures = 0; this.backupNextAttemptAtMs = 0;
    this.primaryLastTradeMs = null;
    this.streamSessions = new StreamSessionTracker();
    this.manualRotation = false; this.failures = 0; this.lastAcceptedTradeMs = null;
    this.lastError = null; this.connectionOpenedAtMs = null; this.sessionId = null;
    this.messageQueue = Promise.resolve();
    this.reconnectPending = true;
    this.paperPersistedRecoveryPending = false; this.paperPersistedStateAgeSeconds = null;
    this.paperEngine = null; this.paperRestoreError = null; this.paperLastEvent = null;
    this.lastPaperScanMonotonicMs = 0;
    this.instanceId = crypto.randomUUID();
    this.instanceStartedAtMs = Date.now();
    this.connectionAttemptReason = "not_started";
    this.diagnostics = { last_open_time_ms: null, last_close_time_ms: null, last_close_code: null,
      last_close_reason: null, last_close_was_clean: null, last_disconnect_cause: null,
      last_alarm_time_ms: null, alarm_count: 0, last_session_id: null, last_message_time_ms: null, message_count: 0, invalid_message_count: 0, last_invalid_message_reason: null,
      normal_rotation_count: 0, last_normal_rotation_time_ms: null };
    this.restorePromise = Promise.all([ctx.storage.get("current_candle"), ctx.storage.get("socket_diagnostics"), ctx.storage.get("paper_engine_disabled")]).then(async ([saved, diagnostics, disabled]) => {
      if (saved && typeof saved === "object") {
        this.current = { ...saved, partial: true, sequences: Array.isArray(saved.sequences) ? saved.sequences : [] };
        this.lastAcceptedTradeMs = Number.isSafeInteger(saved.last_trade_time_ms) ? saved.last_trade_time_ms : null;
      }
      if (diagnostics && typeof diagnostics === "object") this.diagnostics = { ...this.diagnostics, ...diagnostics };
      const savedSessions = await this.ctx.storage.get("stream_sessions");
      this.streamSessions = new StreamSessionTracker(savedSessions);
      await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
      const previousInstanceId = this.diagnostics.instance_id || null;
      this.diagnostics = {
        ...this.diagnostics,
        previous_instance_id: previousInstanceId,
        instance_id: this.instanceId,
        instance_started_at_ms: this.instanceStartedAtMs,
        instance_boot_count: (Number(this.diagnostics.instance_boot_count) || 0) + 1,
        instance_reconstruction_detected: Boolean(previousInstanceId && previousInstanceId !== this.instanceId),
      };
      try {
        await this.ctx.storage.put("socket_diagnostics", this.diagnostics);
      } catch {
        this.lastError = "diagnostics_persist_failed";
      }
      if (disabled) {
        this.paperEngine = null;
        this.paperRestoreError = String(disabled).slice(0, 80);
        this.lastError = this.paperRestoreError;
        return;
      }
      const persisted = this.sql.exec("SELECT payload FROM paper_engine_state WHERE id = 1").toArray()[0];
      if (persisted && typeof persisted.payload === "string") {
        try {
          this.paperEngine = PaperTradingEngine.restoreState(JSON.parse(persisted.payload));
          this.paperPersistedRecoveryPending = Boolean(this.paperEngine.position);
          this.paperPersistedStateAgeSeconds = this.paperEngine.persistedStateAgeSeconds;
          // Restored open positions are flattened at the first fresh upstream trade,
          // never at a stale pre-restart mark. The restored candle is forced partial,
          // so processPaperTrade receives a data-gap flag on that first update.
          this.persistPaperState();
        } catch {
          this.paperEngine = null;
          this.paperRestoreError = "paper_state_restore_failed";
          this.lastError = this.paperRestoreError;
        }
      } else {
        this.paperEngine = new PaperTradingEngine({ capital: 8, maxTradeLossUsdt: 1, dailyLossLimitUsdt: 3, maxLeverage: 3, feeRate: 0.0005, slippageRate: 0.0002 });
        this.paperPersistedRecoveryPending = false; this.paperPersistedStateAgeSeconds = null;
        this.persistPaperState();
      }
    });
  }

  async fetch(request) {
    await this.restorePromise;
    const url = new URL(request.url);
    // A scheduled tick is an independent watchdog: do not trust the in-memory
    // connected flag if the upstream has stopped delivering valid BTC trades.
    // Cloudflare outbound WebSockets only prevent DO eviction for a bounded
    // period, so the minute cron must be able to detect and replace stale sockets.
    if (url.pathname === "/tick" && this.connected && this.socket) {
      // Process every message already accepted from either stream before the
      // watchdog evaluates freshness or promotes the shadow connection.
      await this.messageQueue;
      const activityReference = Number.isSafeInteger(this.primaryLastTradeMs)
        ? this.primaryLastTradeMs : this.connectionOpenedAtMs;
      if (Number.isSafeInteger(activityReference) && Date.now() - activityReference > 30_000) {
        const backupFresh = this.backupSocket && this.backupConnected &&
          Number.isSafeInteger(this.backupLastTradeMs) && Date.now() - this.backupLastTradeMs <= 30_000;
        if (backupFresh) {
          const stalePrimary = this.socket;
          if (this.sessionId) {
            this.streamSessions.close(this.sessionId, Math.min(Date.now(),
              (Number.isSafeInteger(this.primaryLastTradeMs) ? this.primaryLastTradeMs : this.connectionOpenedAtMs) + 30_000));
            await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
          }
          this.socket = this.backupSocket;
          this.sessionId = this.backupSessionId;
          this.connectionOpenedAtMs = this.backupOpenedAtMs;
          this.primaryLastTradeMs = this.backupLastTradeMs;
          this.backupSocket = null;
          this.backupSessionId = null;
          this.backupOpenedAtMs = null;
          this.backupLastTradeMs = null;
          this.backupConnected = false;
          this.connected = true;
          this.connecting = false;
          this.reconnectPending = false;
          this.saveDiagnostics({ last_disconnect_cause: "scheduled_watchdog_primary_timeout_backup_promoted",
            promoted_backup_at_ms: Date.now(), promoted_session_id: this.sessionId });
          try { stalePrimary.close(1011, "primary_trade_timeout"); } catch {}
        } else {
        const staleSocket = this.socket;
        this.socket = null;
        this.connected = false;
        this.connecting = false;
        if (this.sessionId) {
          this.streamSessions.close(this.sessionId, Math.min(Date.now(),
            (Number.isSafeInteger(this.primaryLastTradeMs) ? this.primaryLastTradeMs : this.connectionOpenedAtMs) + 30_000));
          await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
        }
        this.reconnectPending = true;
        if (this.current) {
          this.current.partial = true;
          await this.ctx.storage.put("current_candle", this.current);
        }
        this.saveDiagnostics({
          last_disconnect_cause: "scheduled_watchdog_trade_timeout",
          last_socket_lost_without_close_at_ms: Date.now(),
          last_socket_lost_without_close_reason: "no_valid_trade_within_30s",
          last_socket_lost_session_id: this.sessionId,
          last_socket_lost_instance_id: this.instanceId,
        });
        if (this.backupSocket) {
          if (this.backupSessionId) {
            this.streamSessions.close(this.backupSessionId, Math.min(Date.now(),
              (Number.isSafeInteger(this.backupLastTradeMs) ? this.backupLastTradeMs : this.backupOpenedAtMs) + 30_000));
            await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
          }
          this.scheduleBackupReconnect();
          try { this.backupSocket.close(1011, "primary_stale"); } catch {}
          this.backupSocket = null;
          this.backupConnected = false;
          this.backupSessionId = null;
          this.backupOpenedAtMs = null;
          this.backupLastTradeMs = null;
          }
        try { staleSocket.close(1011, "scheduled_trade_timeout"); } catch {}
        this.scheduleReconnect();
        }
      }
    }
    // Record which request path caused a new socket to be created.
    this.ensureConnected(url.pathname === "/tick" ? "scheduled_tick" : `public_fetch:${url.pathname}`);
    if (url.pathname === "/tick") return json({ ok: true, state: this.connected ? "connected" : this.connecting ? "connecting" : "reconnecting" });
    if (url.pathname === "/health") return json(this.health());
    if (url.pathname === "/paper/state") return json(this.paperHealth());
    if (url.pathname === "/diagnostics") { const health = this.health(); return json({ ...health, paper_engine: this.paperHealth(), diagnosis: diagnoseStream(health) }); }
    if (url.pathname === "/readiness") return json(this.readiness());
    if (url.pathname === "/snapshot") {
      const limit = Math.max(1, Math.min(MAX_LIMIT, Number(url.searchParams.get("limit") || 100)));
      const readiness = this.readiness();
      const rows = this.sql.exec(`SELECT open_time_ms, open, high, low, close, volume,
        first_trade_time_ms, last_trade_time_ms, source_session, status
        FROM candles ORDER BY open_time_ms DESC LIMIT ?`, limit).toArray().reverse();
      return json({
        ...readiness,
        candles: rows,
        ordering: "ascending",
        forming_candle: this.current ? {
          open_time_ms: this.current.open_time_ms,
          open: this.current.open,
          high: this.current.high,
          low: this.current.low,
          close: this.current.close,
          volume: this.current.volume,
          first_trade_time_ms: this.current.first_trade_time_ms,
          last_trade_time_ms: this.current.last_trade_time_ms,
          partial: Boolean(this.current.partial),
          source_session: this.current.source_session || null,
        } : null,
        last_price: this.current && Number.isFinite(this.current.close) ? this.current.close : null,
        last_trade_time_ms: this.lastAcceptedTradeMs,
        upstream_connected: this.connected,
        server_time_ms: Date.now(),
      });
    }
    if (url.pathname === "/candles") {
      const limit = Math.max(1, Math.min(MAX_LIMIT, Number(url.searchParams.get("limit") || 100)));
      const rows = this.sql.exec(`SELECT open_time_ms, open, high, low, close, volume,
        first_trade_time_ms, last_trade_time_ms, source_session, status
        FROM candles ORDER BY open_time_ms DESC LIMIT ?`, limit).toArray();
      return json({
        symbol: SYMBOL,
        interval: "1m",
        ordering: "ascending",
        candles: rows.reverse(),
        // The current bucket is separate from completed history. Consumers may
        // use it only as a live mark; it must never be counted as a closed bar.
        forming_candle: this.current ? {
          open_time_ms: this.current.open_time_ms,
          open: this.current.open,
          high: this.current.high,
          low: this.current.low,
          close: this.current.close,
          volume: this.current.volume,
          first_trade_time_ms: this.current.first_trade_time_ms,
          last_trade_time_ms: this.current.last_trade_time_ms,
          partial: Boolean(this.current.partial),
          source_session: this.current.source_session || null,
        } : null,
        last_price: this.current && Number.isFinite(this.current.close) ? this.current.close : null,
        last_trade_time_ms: this.lastAcceptedTradeMs,
        upstream_connected: this.connected,
        server_time_ms: Date.now(),
      });
    }
    return json({ error: "not_found" }, 404);
  }

  persistPaperState() {
    if (!this.paperEngine) return;
    const payload = JSON.stringify(this.paperEngine.exportState());
    this.sql.exec("INSERT INTO paper_engine_state (id, payload, updated_at_ms) VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at_ms = excluded.updated_at_ms", payload, Date.now());
  }

  async persistPaperStateOrDisable() {
    try {
      this.persistPaperState();
    } catch {
      // If the checkpoint cannot be committed, stop this in-memory engine.
      // A later reconstruction will force a data-gap close before any new entry.
      this.paperEngine = null;
      this.paperRestoreError = "paper_state_persist_failed";
      this.lastError = this.paperRestoreError;
      try { await this.ctx.storage.put("paper_engine_disabled", this.paperRestoreError); } catch {}
    }
  }

  paperHealth() {
    const e = this.paperEngine;
    return { engine: "server_paper_v1", available: Boolean(e), restore_error: this.paperRestoreError, paper_only: true, live_orders_enabled: false,
      halted: e ? e.halted : true, halt_reason: e ? e.haltReason : "PAPER_STATE_UNAVAILABLE",
      entries_paused: e ? e.entriesPaused : true, cash_usdt: e ? e.cash : null, equity_usdt: e ? e.equity : null,
      daily_loss_floor_usdt: e ? e.dailyLossFloor : null, max_trade_loss_usdt: e ? e.maxTradeLossUsdt : null,
      daily_loss_limit_usdt: e ? e.dailyLossLimitUsdt : null, open_position: e ? e.position : null,
      closed_trades: e ? e.closedTrades.length : null, scans: e ? e.scans : null, last_event: this.paperLastEvent,
      last_state_saved_at_utc: e ? e.stateSavedAtUtc : null };
  }

  paperSnapshot() {
    const rows = this.sql.exec("SELECT open_time_ms, open, high, low, close, volume, first_trade_time_ms, last_trade_time_ms, source_session, status FROM candles ORDER BY open_time_ms DESC LIMIT ?", MAX_LIMIT).toArray().reverse();
    const forming = this.current ? { open_time_ms: this.current.open_time_ms, open: this.current.open, high: this.current.high, low: this.current.low, close: this.current.close, volume: this.current.volume, first_trade_time_ms: this.current.first_trade_time_ms, last_trade_time_ms: this.current.last_trade_time_ms, partial: Boolean(this.current.partial), source_session: this.current.source_session || null } : null;
    return { symbol: SYMBOL, interval: "1m", candles: rows, forming_candle: forming, contiguous_closed_candles: contiguousTailCount(rows), last_trade_time_ms: this.lastAcceptedTradeMs, server_time_ms: Date.now(), upstream_connected: this.connected, reconnect_check_pending: this.reconnectPending };
  }

  async processPaperTrade(trade, { gapDetected = false, riskGapDetected = false } = {}) {
    const e = this.paperEngine;
    if (!e) return;
    try {
      if (riskGapDetected && e.position) {
        this.paperLastEvent = e.haltForDataGap(SYMBOL, trade.price);
        await this.persistPaperStateOrDisable();
        return;
      }
      // A bounded reconnect gap invalidates new-entry history, but an existing
      // position still follows its normal stop/target/loss rules on this fresh tick.
      if (e.position) {
        const tick = e.processTick(SYMBOL, trade.price);
        if (tick) this.paperLastEvent = tick;
      }
      if (e.halted && (e.haltReason === "DATA_GAP" || e.haltReason === "DAILY_MAX_LOSS")) {
        const recoverySnapshot = this.paperSnapshot();
        if (isServerPaperSnapshotReady(recoverySnapshot, recoverySnapshot.server_time_ms)) {
          if (e.haltReason === "DATA_GAP" && e.dataGapRearmBlockReason() === null) {
            e.rearmAfterDataGap();
          } else if (e.haltReason === "DAILY_MAX_LOSS" && e.dailyResetAvailable()) {
            e.rearmAfterDailyReset();
          }
        }
      }
      const monotonic = performance.now();
      if (!e.halted && monotonic - this.lastPaperScanMonotonicMs >= PAPER_SCAN_INTERVAL_MS) {
        this.lastPaperScanMonotonicMs = monotonic;
        const snapshot = this.paperSnapshot();
        const candidate = buildPaperCandidate(snapshot, trade.price, snapshot.server_time_ms);
        if (candidate) {
          const scan = e.processScan([candidate]);
          if (scan.events.length) this.paperLastEvent = scan.events[scan.events.length - 1];
        }
      }
      await this.persistPaperStateOrDisable();
    } catch {
      // Strategy, accounting, or storage faults must never leave a runnable engine.
      this.paperEngine = null;
      this.paperRestoreError = "paper_runtime_error";
      this.lastError = this.paperRestoreError;
      try { await this.ctx.storage.put("paper_engine_disabled", this.paperRestoreError); } catch {}
    }
  }

  health() {
    return { service: "tabdeal-btc-candle-ingest", mode: "read_only", trading_enabled: false,
      symbol: SYMBOL, upstream: this.connected ? "connected" : this.connecting ? "connecting" : "disconnected",
      last_accepted_trade_time_ms: this.lastAcceptedTradeMs, last_error: this.lastError,
      reconnect_failures: this.failures, current_candle_partial: this.current ? Boolean(this.current.partial) : null,
      primary_last_trade_time_ms: this.primaryLastTradeMs,
      backup_connected: Boolean(this.backupSocket && this.backupConnected),
      backup_last_trade_time_ms: this.backupLastTradeMs,
      active_stream_count: this.streamSessions.activeCount,
      paper_engine: this.paperHealth(), socket_diagnostics: { ...this.diagnostics }, server_time_ms: Date.now() };
  }

  readiness() {
    const rows = this.sql.exec("SELECT open_time_ms FROM candles ORDER BY open_time_ms DESC LIMIT 23").toArray().reverse();
    const contiguous = contiguousTailCount(rows);
    return { symbol: SYMBOL, interval: "1m", required_closed_candles: REQUIRED_CANDLES,
      contiguous_closed_candles: contiguous,
      ready: contiguous >= REQUIRED_CANDLES && this.connected && Boolean(this.current) && !this.current.partial && Number.isSafeInteger(this.lastAcceptedTradeMs) && Date.now() - this.lastAcceptedTradeMs <= 30_000,
      upstream_connected: this.connected, last_accepted_trade_time_ms: this.lastAcceptedTradeMs,
      current_candle_partial: this.current ? Boolean(this.current.partial) : null,
      forming_candle: this.current ? {
        open_time_ms: this.current.open_time_ms,
        open: this.current.open, high: this.current.high, low: this.current.low,
        close: this.current.close, volume: this.current.volume,
        first_trade_time_ms: this.current.first_trade_time_ms,
        last_trade_time_ms: this.current.last_trade_time_ms,
        partial: Boolean(this.current.partial),
        source_session: this.current.source_session || null,
      } : null,
      last_price: this.current && Number.isFinite(this.current.close) ? this.current.close : null,
      server_time_ms: Date.now(),
      last_closed_open_time_ms: rows.length ? rows[rows.length - 1].open_time_ms : null };
  }

  ensureConnected(reason = "unspecified") {
    if (this.connected || this.connecting) return;
    this.connectionAttemptReason = reason;
    this.connecting = true; this.manualRotation = false;
    try {
      const socket = new WebSocket(UPSTREAM_URL); this.socket = socket;
      socket.addEventListener("open", () => {
        if (this.socket !== socket) { socket.close(1000, "superseded_socket"); return; }
        this.connected = true; this.connecting = false; this.failures = 0; this.lastError = null; this.connectionOpenedAtMs = Date.now(); this.primaryLastTradeMs = null;
        const previousSessionId = this.diagnostics.last_session_id;
        const previousOpen = this.diagnostics.last_open_time_ms;
        const previousClose = this.diagnostics.last_close_time_ms;
        const previousSessionMissingClose = Boolean(previousSessionId && previousOpen && (!previousClose || previousClose < previousOpen));
        this.sessionId = crypto.randomUUID();
        this.streamSessions.open(this.sessionId, this.connectionOpenedAtMs);
        this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
        this.saveDiagnostics({ last_open_time_ms: this.connectionOpenedAtMs, last_session_id: this.sessionId,
          previous_session_id: previousSessionId || null,
          previous_session_missing_close: previousSessionMissingClose,
          last_session_instance_id: this.instanceId,
          last_open_instance_id: this.instanceId,
          last_open_reason: this.connectionAttemptReason,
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
      socket.addEventListener("close", (event) => this.handleSocketClose(socket, event));
    } catch (error) {
      this.connecting = false; this.lastError = `websocket_constructor:${error?.name || "Error"}`;
      this.saveDiagnostics({ last_disconnect_cause: "websocket_constructor_error" });
      this.scheduleReconnect();
    }
  }

  ensureBackupConnected() {
    if (this.backupSocket || this.backupConnected || !this.connected || !this.socket ||
        Date.now() < this.backupNextAttemptAtMs) return;
    let socket;
    try {
      socket = new WebSocket(UPSTREAM_URL);
      this.backupSocket = socket;
      this.backupConnectStartedAtMs = Date.now();
      socket.addEventListener("open", () => {
        if (this.backupSocket !== socket) { try { socket.close(1000, "superseded_backup"); } catch {} return; }
        this.backupConnected = true;
        this.backupConnectStartedAtMs = null;
        this.backupFailures = 0;
        this.backupNextAttemptAtMs = 0;
        this.backupOpenedAtMs = Date.now();
        this.backupLastTradeMs = null;
        this.backupSessionId = crypto.randomUUID();
        this.streamSessions.open(this.backupSessionId, this.backupOpenedAtMs);
        this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
        this.saveDiagnostics({ backup_open_time_ms: this.backupOpenedAtMs, backup_session_id: this.backupSessionId });
        try { socket.send(SYMBOL); } catch { try { socket.close(1011, "backup subscribe failed"); } catch {} }
      });
      socket.addEventListener("message", (event) => {
        // Merge both subscriptions into one serialized OHLCV stream. The
        // shadow remains independently tracked for failover decisions.
        if (this.socket === socket) {
          this.queueSocketMessage(socket, event.data);
          return;
        }
        if (this.backupSocket !== socket) return;
        const parsed = parseTradeMessage(event.data, { now: Date.now() });
        if (parsed.ok) {
          this.backupLastTradeMs = Number.isSafeInteger(this.backupLastTradeMs)
            ? Math.max(this.backupLastTradeMs, parsed.timestamp_ms) : parsed.timestamp_ms;
            this.queueSocketMessage(socket, event.data, this.backupSessionId, "backup");
        }
      });
      socket.addEventListener("error", () => {
        if (this.socket === socket) {
          this.lastError = "upstream_websocket_error";
          this.saveDiagnostics({ last_disconnect_cause: "promoted_backup_websocket_error" });
        } else if (this.backupSocket === socket) {
          this.saveDiagnostics({ backup_last_error: "websocket_error" });
        }
      });
      socket.addEventListener("close", (event) => {
        if (this.socket === socket) {
          return this.handleSocketClose(socket, event);
        }
        if (this.backupSocket !== socket) return;
        const closedAt = Date.now();
        if (this.backupSessionId) {
          const lastVerified = Number.isSafeInteger(this.backupLastTradeMs) ? this.backupLastTradeMs : this.backupOpenedAtMs;
          this.streamSessions.close(this.backupSessionId, Math.min(closedAt, lastVerified + 30_000));
          this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
        }
        const orderlyBackupRotation = Number.isInteger(event.code) && event.code === 1000 && /please\s+reconnect/i.test(String(event.reason || ""));
        this.scheduleBackupReconnect({ normalRotation: orderlyBackupRotation });
        this.backupSocket = null;
        this.backupConnected = false;
        this.backupSessionId = null;
        this.backupOpenedAtMs = null;
        this.backupLastTradeMs = null;
        this.backupConnectStartedAtMs = null;
        this.saveDiagnostics({ backup_close_time_ms: closedAt, backup_close_code: Number.isInteger(event.code) ? event.code : null });
        this.ctx.storage.setAlarm(Date.now() + KEEPALIVE_ALARM_MS);
      });
    } catch (error) {
      this.backupSocket = null;
      this.backupConnected = false;
      this.backupConnectStartedAtMs = null;
      this.scheduleBackupReconnect();
      this.saveDiagnostics({ backup_last_error: "constructor:" + (error?.name || "Error") });
    }
  }

  scheduleBackupReconnect({ normalRotation = false } = {}) {
    if (normalRotation) {
      this.backupNextAttemptAtMs = Date.now() + 1_000;
      return;
    }
    this.backupFailures = Math.min(this.backupFailures + 1, 10);
    const base = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * (2 ** (this.backupFailures - 1)));
    const jitter = Math.floor(Math.random() * Math.min(5_000, base / 4));
    this.backupNextAttemptAtMs = Date.now() + base + jitter;
  }

  queueSocketMessage(socket, data, sessionId = null, streamRole = null) {
    // Accept only events from a currently owned socket. Once accepted into the
    // serialized queue, process them even if that socket closes before the
    // queue drains; otherwise valid final trades disappear during handover.
    const isPrimary = this.socket === socket;
    const isBackup = this.backupSocket === socket && this.backupConnected;
    if (!isPrimary && !isBackup) return;
    const acceptedSessionId = sessionId || (isPrimary ? this.sessionId : this.backupSessionId);
    const acceptedRole = streamRole || (isPrimary ? "primary" : "backup");
    this.messageQueue = this.messageQueue.then(() => {
      this.diagnostics.last_message_time_ms = Date.now();
      this.diagnostics.message_count += 1;
      return this.onMessage(data, Date.now(), acceptedSessionId, acceptedRole);
    }).catch(() => { this.lastError = "trade_persist_failed"; });
  }

  saveDiagnostics(patch) {
    this.diagnostics = { ...this.diagnostics, ...patch };
    this.ctx.storage.put("socket_diagnostics", this.diagnostics).catch(() => {
      this.lastError = "diagnostics_persist_failed";
    });
  }

  async handleSocketClose(socket, event = {}) {
    // Drain already-received primary messages before switching ownership. This
    // avoids dropping the final queued trades at an orderly upstream rotation.
    if (this.socket !== socket) return;
    await this.messageQueue;
    if (this.socket !== socket) return;
    this.connected = false;
    this.connecting = false;
    this.reconnectPending = true;
    const closeCode = Number.isInteger(event.code) ? event.code : null;
    const closeReason = typeof event.reason === "string" ? event.reason.slice(0, 160) : "";
    // Tabdeal intentionally rotates this public broadcast with a normal 1000
    // close and the reason "please reconnect". This is not a failed connection:
    // do not apply exponential failure backoff to an orderly server rotation.
    const normalUpstreamRotation = closeCode === 1000 && /please\s+reconnect/i.test(closeReason);
    const closedAt = Date.now();
    if (this.sessionId) {
      const lastVerified = Number.isSafeInteger(this.primaryLastTradeMs) ? this.primaryLastTradeMs : this.connectionOpenedAtMs;
      this.streamSessions.close(this.sessionId, Math.min(closedAt, lastVerified + 30_000));
      this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
    }
    this.saveDiagnostics({
      last_close_time_ms: closedAt,
      last_close_code: closeCode,
      last_close_reason: closeReason || null,
      last_close_was_clean: typeof event.wasClean === "boolean" ? event.wasClean : null,
      last_disconnect_cause: this.manualRotation ? "manual_rotation" : normalUpstreamRotation ? "upstream_requested_rotation" : "upstream_close",
      ...(normalUpstreamRotation ? { normal_rotation_count: (this.diagnostics.normal_rotation_count || 0) + 1, last_normal_rotation_time_ms: closedAt } : {})
    });
    const backupFresh = this.backupSocket && this.backupConnected &&
      Number.isSafeInteger(this.backupLastTradeMs) && closedAt - this.backupLastTradeMs <= 30_000;
    if (backupFresh) {
      // Promote the already-subscribed shadow stream. Its session overlaps the
      // primary session, so closing the primary must not invalidate the candle.
      this.socket = this.backupSocket;
      this.sessionId = this.backupSessionId;
      this.connectionOpenedAtMs = this.backupOpenedAtMs;
      this.primaryLastTradeMs = this.backupLastTradeMs;
      this.backupSocket = null;
      this.backupSessionId = null;
      this.backupOpenedAtMs = null;
      this.backupLastTradeMs = null;
      this.backupConnected = false;
      this.connected = true;
      this.connecting = false;
      this.reconnectPending = false;
      this.saveDiagnostics({ promoted_backup_at_ms: closedAt, promoted_session_id: this.sessionId });
      this.ctx.storage.setAlarm(Date.now() + KEEPALIVE_ALARM_MS);
      return;
    }
    if (this.current) {
      this.current.partial = true;
      this.ctx.storage.put("current_candle", this.current);
    }
    if (!this.manualRotation) this.scheduleReconnect({ normalRotation: normalUpstreamRotation });
  }

  scheduleReconnect({ normalRotation = false } = {}) {
    if (normalRotation) {
      // Small bounded delay prevents a tight reconnect loop while avoiding the
      // multi-minute exponential waits that create candle-history gaps.
      const jitter = Math.floor(Math.random() * 500);
      this.ctx.storage.setAlarm(Date.now() + 1_000 + jitter);
      return;
    }
    this.failures = Math.min(this.failures + 1, 10);
    const base = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * (2 ** (this.failures - 1)));
    const jitter = Math.floor(Math.random() * Math.min(5_000, base / 4));
    this.ctx.storage.setAlarm(Date.now() + base + jitter);
  }

  async alarm() {
    await this.restorePromise;
    const alarmNow = Date.now();
    this.saveDiagnostics({ last_alarm_time_ms: alarmNow, alarm_count: this.diagnostics.alarm_count + 1 });
    // A socket constructor can succeed while its handshake silently stalls.
    // Bound this pre-open state too, or backupSocket can block all retries.
    if (this.backupSocket && !this.backupConnected &&
        Number.isSafeInteger(this.backupConnectStartedAtMs) &&
        alarmNow - this.backupConnectStartedAtMs > 30_000) {
      const stalledSocket = this.backupSocket;
      this.backupSocket = null;
      this.backupConnectStartedAtMs = null;
      this.scheduleBackupReconnect();
      try { stalledSocket.close(1011, "backup_handshake_timeout"); } catch {}
      this.saveDiagnostics({ backup_last_error: "backup_handshake_timeout", backup_closed_at_ms: alarmNow });
    }
    if (this.backupSocket && this.backupConnected &&
        (!Number.isSafeInteger(this.backupLastTradeMs) || alarmNow - this.backupLastTradeMs > 30_000)) {
      if (this.backupSessionId) {
        this.streamSessions.close(this.backupSessionId, Math.min(alarmNow,
          (Number.isSafeInteger(this.backupLastTradeMs) ? this.backupLastTradeMs : this.backupOpenedAtMs) + 30_000));
        await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
      }
      this.scheduleBackupReconnect();
      try { this.backupSocket.close(1011, "backup_trade_timeout"); } catch {}
      this.saveDiagnostics({ backup_last_error: "backup_trade_timeout", backup_closed_at_ms: alarmNow });
      this.backupSocket = null;
      this.backupConnected = false;
      this.backupSessionId = null;
      this.backupOpenedAtMs = null;
      this.backupLastTradeMs = null;
    }
    if (this.connected && this.socket) {
      const tradeAge = Number.isSafeInteger(this.primaryLastTradeMs) ? Date.now() - this.primaryLastTradeMs : Infinity;
      if (tradeAge <= 30_000) {
        // Maintain a staggered shadow subscription. Both feeds are merged into
        // one serialized OHLCV stream; mirrored events are deduplicated by ID/signature.
        if (!this.backupSocket && Date.now() - this.connectionOpenedAtMs >= 180_000) {
          this.ensureBackupConnected();
        }
        this.ctx.storage.setAlarm(Date.now() + KEEPALIVE_ALARM_MS);
        return;
      }
      const backupFresh = this.backupSocket && this.backupConnected &&
        Number.isSafeInteger(this.backupLastTradeMs) && Date.now() - this.backupLastTradeMs <= 30_000;
      if (backupFresh) {
        const stalePrimary = this.socket;
        if (this.sessionId) {
          this.streamSessions.close(this.sessionId, Math.min(Date.now(),
            (Number.isSafeInteger(this.primaryLastTradeMs) ? this.primaryLastTradeMs : this.connectionOpenedAtMs) + 30_000));
          await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
        }
        this.socket = this.backupSocket;
        this.sessionId = this.backupSessionId;
        this.connectionOpenedAtMs = this.backupOpenedAtMs;
        this.primaryLastTradeMs = this.backupLastTradeMs;
        this.backupSocket = null;
        this.backupSessionId = null;
        this.backupOpenedAtMs = null;
        this.backupLastTradeMs = null;
        this.backupConnected = false;
        this.connected = true;
        this.connecting = false;
        this.reconnectPending = false;
        this.saveDiagnostics({ last_disconnect_cause: "primary_trade_timeout_backup_promoted",
          promoted_backup_at_ms: Date.now(), promoted_session_id: this.sessionId });
        try { stalePrimary.close(1011, "primary_trade_timeout"); } catch {}
        this.ctx.storage.setAlarm(Date.now() + KEEPALIVE_ALARM_MS);
        return;
      }
      this.lastError = "upstream_trade_timeout";
      const staleSocket = this.socket;
      this.saveDiagnostics({
        last_disconnect_cause: "keepalive_trade_timeout",
        last_socket_lost_without_close_at_ms: Date.now(),
        last_socket_lost_without_close_reason: "keepalive_trade_timeout",
        last_socket_lost_session_id: this.sessionId,
        last_socket_lost_instance_id: this.instanceId,
      });
      this.socket = null;
      this.connected = false;
      this.connecting = false;
      if (this.sessionId) {
        this.streamSessions.close(this.sessionId, Math.min(Date.now(),
          (Number.isSafeInteger(this.primaryLastTradeMs) ? this.primaryLastTradeMs : this.connectionOpenedAtMs) + 30_000));
        await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
      }
      if (this.current) {
        this.current.partial = true;
        await this.ctx.storage.put("current_candle", this.current);
      }
      if (this.backupSocket) {
        if (this.backupSessionId) {
          this.streamSessions.close(this.backupSessionId, Math.min(Date.now(),
            (Number.isSafeInteger(this.backupLastTradeMs) ? this.backupLastTradeMs : this.backupOpenedAtMs) + 30_000));
          await this.ctx.storage.put("stream_sessions", this.streamSessions.snapshot());
        }
        try { this.backupSocket.close(1011, "primary_stale"); } catch {}
        this.backupSocket = null;
        this.backupConnected = false;
        this.backupSessionId = null;
        this.backupOpenedAtMs = null;
        this.backupLastTradeMs = null;
      }
      try { staleSocket.close(1011, "stale_upstream"); } catch {}
      this.scheduleReconnect();
      return;
    }
    this.ensureConnected("alarm_reconnect");
  }

  async onMessage(data, now = Date.now(), sourceSessionId = this.sessionId, streamRole = "primary") {
    if (typeof data !== "string") return;
    const trade = parseTradeMessage(data, { now });
    if (!trade.ok) {
      this.diagnostics.invalid_message_count += 1;
      this.diagnostics.last_invalid_message_reason = trade.reason;
      return;
    }
    this.lastAcceptedTradeMs = Number.isSafeInteger(this.lastAcceptedTradeMs)
      ? Math.max(this.lastAcceptedTradeMs, trade.timestamp_ms) : trade.timestamp_ms;
    if (streamRole === "primary") {
      this.primaryLastTradeMs = Number.isSafeInteger(this.primaryLastTradeMs)
        ? Math.max(this.primaryLastTradeMs, trade.timestamp_ms) : trade.timestamp_ms;
    }
    const bucket = Math.floor(trade.timestamp_ms / INTERVAL_MS) * INTERVAL_MS;
    const lastClosedRow = this.sql.exec("SELECT open_time_ms FROM candles ORDER BY open_time_ms DESC LIMIT 1").toArray()[0];
    const lastClosedOpen = lastClosedRow ? Number(lastClosedRow.open_time_ms) : null;

    // Late prints from the overlapping feed refine OHLCV but do not move the
    // latest close backwards or trigger tick-level paper position logic.
    if (this.current && bucket === this.current.open_time_ms &&
        trade.timestamp_ms < this.current.last_trade_time_ms) {
      // Overlapping sockets can deliver the same event in a different order.
      // Merge unique late prints into OHLCV; event signatures suppress mirrored
      // copies already received from the other socket.
      const late = applyTradeToCandle(this.current, trade);
      if (late.accepted) {
        this.current.source_session = sourceSessionId || this.current.source_session;
        await this.ctx.storage.put("current_candle", this.current);
      }
      return;
    }
    if (this.current && bucket < this.current.open_time_ms) {
      this.current.partial = true;
      this.reconnectPending = true;
      this.lastError = "out_of_order_trade_invalidated_warmup";
      await this.ctx.storage.put("current_candle", this.current);
      return;
    }
    if (!this.current && lastClosedOpen !== null && bucket <= lastClosedOpen) return;

    let gapDetected = false;
    let riskGapDetected = false;
    const resuming = this.reconnectPending;
    if (resuming) {
      const resumeBucket = this.current ? this.current.open_time_ms : lastClosedOpen;
      const referenceBucket = lastClosedOpen !== null ? lastClosedOpen : resumeBucket;
      const adjacentResume = resumeBucket !== null && bucket === resumeBucket + INTERVAL_MS;
      const missingMinutes = adjacentResume || referenceBucket === null ? 0 :
        Math.max(0, Math.floor((bucket - referenceBucket) / INTERVAL_MS) - 1);
      if (missingMinutes > 0) {
        gapDetected = true;
        riskGapDetected = missingMinutes > 2 || lastClosedOpen === null;
        this.lastError = "reconnect_gap_missing_" + missingMinutes + "_minutes";
      }
    } else if (this.current) {
      if (bucket > this.current.open_time_ms + INTERVAL_MS) {
        gapDetected = true;
        riskGapDetected = true;
        this.lastError = "market_data_gap_detected";
      }
    } else if (lastClosedOpen !== null && bucket !== lastClosedOpen + INTERVAL_MS) {
      gapDetected = true;
      riskGapDetected = true;
      this.lastError = "market_data_gap_after_finalization";
    }

    if (this.paperPersistedRecoveryPending) {
      const savedAt = this.paperEngine ? Date.parse(this.paperEngine.stateSavedAtUtc) : NaN;
      const age = Number.isFinite(savedAt) ? Math.max(0, (Date.now() - savedAt) / 1000) : NaN;
      if (!Number.isFinite(age) || age > 300) riskGapDetected = true;
      this.paperPersistedRecoveryPending = false;
      this.paperPersistedStateAgeSeconds = null;
    }

    if (!this.current) {
      this.current = { ...newCandle(trade, resuming || !(this.connectionOpenedAtMs < bucket)), source_session: sourceSessionId };
    } else if (bucket === this.current.open_time_ms) {
      const result = applyTradeToCandle(this.current, trade);
      if (!result.accepted) return;
      this.current.source_session = sourceSessionId || this.current.source_session;
    } else {
      const previous = this.current;
      previous.partial = !this.streamSessions.coversMinute(previous.open_time_ms, previous.open_time_ms + INTERVAL_MS);
      if (!previous.partial) this.persistComplete(previous);
      const nextMinuteCanBeComplete = this.streamSessions.coversMinute(bucket, bucket + INTERVAL_MS);
      this.current = { ...newCandle(trade, resuming || !nextMinuteCanBeComplete), source_session: sourceSessionId };
    }

    this.reconnectPending = false;
    await this.ctx.storage.put("current_candle", this.current);
    await this.processPaperTrade(trade, { gapDetected, riskGapDetected });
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
