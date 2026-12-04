"""Read-only public market-data ingestion, independent of paper execution.

This worker owns only a WebSocket subscription, a candle builder and durable
candle storage. It deliberately has no dependency on paper engines,
coordinators, signals, intents, account credentials or order APIs.
"""
import math
import threading
import certifi
import time

from android_tls import tabdeal_websocket_ssl_options
from candle_archive import (
    count_closed_candles, load_latest_contiguous_candles,
    record_closed_candles,
)
from candle_history import save_candle_cache, validate_closed_candles
from market_candles import TradeCandleBuilder
from trade_stream_probe import (
    BROADCAST_URL,
    is_trade_timestamp_fresh,
    parse_trade_message,
)
from trade_stream_watchdog import TradeStreamWatchdog, reconnect_backoff_seconds


class ReadOnlyMarketDataWorker:
    """Collect and persist verified candles; never evaluates or executes trades."""

    def __init__(
        self, symbol, archive_path, cache_path=None, stop_event=None,
        on_status=None, on_health=None, websocket_app_factory=None,
        clock=None, sleep=None, handshake_timeout=15.0,
    ):
        if not isinstance(symbol, str) or not symbol.endswith("_USDT"):
            raise ValueError("symbol must be an exchange-native USDT futures symbol")
        if isinstance(handshake_timeout, bool):
            raise ValueError("handshake_timeout must be positive and finite")
        try:
            handshake_timeout = float(handshake_timeout)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("handshake_timeout must be positive and finite")
        if not math.isfinite(handshake_timeout) or handshake_timeout <= 0:
            raise ValueError("handshake_timeout must be positive and finite")
        self.handshake_timeout = handshake_timeout
        self.symbol = symbol.upper()
        self.archive_path = archive_path
        self.cache_path = cache_path
        self.stop_event = stop_event or threading.Event()
        self.on_status = on_status
        self.on_health = on_health
        self.websocket_app_factory = websocket_app_factory
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.builder = TradeCandleBuilder(self.symbol, max_candles=2000)
        self._lock = threading.RLock()
        self._ws = None
        # Session-local counters reset when Android recreates this worker. Keep
        # an explicit session marker and startup restore snapshot so a fresh
        # worker cannot be mistaken for an in-session candle-history reset.
        self.worker_started_at_ms = int(time.time() * 1000)
        self._health = {
            "worker_started_at_ms": self.worker_started_at_ms,
            "startup_restored_closed_candles": None,
            "startup_latest_closed_open_time_ms": None,
            "latest_closed_open_time_ms": None,
            "mode": "read_only_market_data",
            "worker_phase": "idle",
            "symbol": self.symbol,
            "websocket_connected": False,
            "received_messages": 0,
            "valid_market_trades": 0,
            "closed_candles": 0,
            "durable_candle_count": 0,
            "last_error": "",
            "live_orders": False,
            "paper_execution": False,
        }
        # Restore only the newest contiguous, fully closed run from SQLite.
        # This is read-only market history; it cannot start the paper engine.
        self._restore_startup_history()

    def _restore_startup_history(self):
        """Restore verified closed bars before the first WebSocket trade arrives."""
        try:
            now_ms = int(time.time() * 1000)
            rows = load_latest_contiguous_candles(
                self.archive_path, self.symbol, now_ms,
                interval_ms=self.builder.interval_ms,
                limit=self.builder.closed.maxlen,
            )
            restored = self.builder.restore_closed_candles(rows) if rows else 0
            durable_count = count_closed_candles(
                self.archive_path, self.symbol, self.builder.interval_ms
            )
            latest_closed = self.builder.closed[-1][0] if self.builder.closed else None
            self._publish(
                closed_candles=restored,
                durable_candle_count=durable_count,
                startup_restored_closed_candles=restored,
                startup_latest_closed_open_time_ms=latest_closed,
                latest_closed_open_time_ms=latest_closed,
                startup_restore_error="",
            )
            return restored
        except Exception as exc:
            # A damaged archive must not crash app startup or be fed to indicators.
            self._publish(
                startup_restored_closed_candles=0,
                startup_restore_error="{}: {}".format(type(exc).__name__, str(exc)[:160]),
            )
            return 0

    def _publish(self, **values):
        with self._lock:
            self._health.update(values)
            snapshot = dict(self._health)
        if callable(self.on_health):
            try:
                self.on_health(snapshot)
            except Exception:
                pass
        return snapshot

    def status(self):
        with self._lock:
            return dict(self._health)

    def _publish_builder_diagnostics(self, finalize_reason=None):
        """Expose why the read-only candle window grows, pauses, or resets."""
        snapshot = self.builder.status()
        current = self.builder.current
        values = {
            "closed_candles": snapshot["closed_candles"],
            "builder_ready": snapshot["ready"],
            "builder_gaps": snapshot["gaps"],
            "builder_reconnect_count": snapshot["reconnect_count"],
            "builder_history_clear_count": snapshot["history_clear_count"],
            "builder_last_history_clear_reason": snapshot["last_history_clear_reason"],
            "builder_last_gap_missing_minutes": snapshot["last_gap_missing_minutes"],
            "builder_partial_buckets_discarded": snapshot["partial_buckets_discarded"],
            "builder_last_reset_reason": snapshot["last_reset_reason"],
            "builder_reconnect_check_pending": snapshot["reconnect_check_pending"],
            "builder_reconnect_warmup_pending": snapshot["reconnect_warmup_pending"],
            "builder_has_forming_candle": snapshot["has_forming_candle"],
            "builder_forming_open_time_ms": current["open_time"] if current else None,
            "latest_closed_open_time_ms": (
                self.builder.closed[-1][0] if self.builder.closed else None
            ),
            "builder_last_trade_timestamp_ms": self.builder.last_timestamp_ms,
        }
        if finalize_reason is not None:
            values["last_finalize_reason"] = str(finalize_reason)
        return self._publish(**values)

    def sync_builder_snapshot(self):
        """Publish restored candle history before the first live trade arrives."""
        with self._lock:
            closed_count = len(self.builder.closed)
            builder_ready = bool(self.builder.is_ready)
        durable_count = count_closed_candles(
            self.archive_path, self.symbol, self.builder.interval_ms
        )
        latest_closed = (
            self.builder.closed[-1][0] if self.builder.closed else None
        )
        return self._publish(
            closed_candles=closed_count,
            durable_candle_count=durable_count,
            builder_ready=builder_ready,
            startup_restored_closed_candles=closed_count,
            startup_latest_closed_open_time_ms=latest_closed,
            latest_closed_open_time_ms=latest_closed,
        )

    def stop(self):
        """Flush verified closed bars before stopping; retain worker on flush failure."""
        try:
            self.flush_closed_candles()
        except Exception as exc:
            self._publish(
                last_error="stop_flush_failed: {}".format(type(exc).__name__)
            )
            return False
        self.stop_event.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        return True

    def process_message(self, message, now_ms=None):
        """Validate one broadcast frame; accept only this symbol's fresh trades."""
        self._publish(received_messages=self._health["received_messages"] + 1)
        parsed = parse_trade_message(message)
        if not parsed.get("ok"):
            return {"accepted": False, "reason": parsed.get("reason", "invalid_message")}
        if parsed.get("symbol") != self.symbol:
            return {"accepted": False, "reason": "symbol_mismatch"}
        if not is_trade_timestamp_fresh(parsed.get("timestamp_ms"), now_ms=now_ms):
            return {"accepted": False, "reason": "stale_trade"}
        with self._lock:
            previous_latest_closed = (
                self.builder.closed[-1][0] if self.builder.closed else None
            )
            result = self.builder.add_trade(parsed)
            if not result.get("accepted"):
                return result
            self._publish(
                valid_market_trades=self._health["valid_market_trades"] + 1,
                last_trade_timestamp_ms=parsed["timestamp_ms"],
            )
            # add_trade() closes the previous candle when the next minute's
            # first trade arrives. That rollover is the normal close path;
            # finalize_due() below applies to the NEW forming candle and will
            # usually return watermark_not_due. Persist whenever either path
            # advanced the latest closed candle, not only when finalize_due()
            # itself performed the close.
            finalized = self.builder.finalize_due(
                parsed["timestamp_ms"], grace_ms=30_000
            )
            latest_closed = (
                self.builder.closed[-1][0] if self.builder.closed else None
            )
            candle_closed = (
                latest_closed is not None
                and latest_closed != previous_latest_closed
            )
            if candle_closed:
                self._persist_closed_candles()
            closed_count = len(self.builder.closed)
            ready = bool(self.builder.is_ready)
        finalize_reason = finalized.get("reason")
        if candle_closed and not finalized.get("finalized"):
            finalize_reason = "closed_on_bucket_rollover"
        self._publish_builder_diagnostics(finalize_reason)
        return {"accepted": True, "builder": result, "finalized": finalized,
                "candle_closed": candle_closed}

    def flush_closed_candles(self):
        """Persist a consistent closed-candle snapshot for lifecycle callbacks."""
        with self._lock:
            return self._persist_closed_candles()

    def _persist_closed_candles(self):
        with self._lock:
            rows = validate_closed_candles(
                list(self.builder.closed), int(time.time() * 1000),
                interval_ms=self.builder.interval_ms,
                limit=self.builder.closed.maxlen,
            )
        if not rows:
            return 0
        count = record_closed_candles(
            self.archive_path, self.symbol, rows,
            interval_ms=self.builder.interval_ms,
        )
        if self.cache_path:
            save_candle_cache(self.cache_path, self.symbol, rows)
        self._publish(durable_candle_count=count)
        return count

    def run(self):
        """Run bounded reconnects until stopped; transport errors never enable trading."""
        try:
            import websocket
        except Exception as exc:
            self._publish(worker_phase="unavailable",
                          last_error="websocket_import: {}".format(type(exc).__name__))
            return

        factory = self.websocket_app_factory or websocket.WebSocketApp
        attempt = 0
        connected_once = False
        while not self.stop_event.is_set():
            attempt += 1
            watchdog = TradeStreamWatchdog(silence_timeout=45.0, clock=self.clock)
            socket_state = {"opened": False, "error": None}
            handshake_complete = threading.Event()

            def on_open(ws):
                nonlocal connected_once
                if connected_once:
                    self.builder.reset_after_reconnect()
                connected_once = True
                socket_state["opened"] = True
                handshake_complete.set()
                watchdog.connected()
                self._ws = ws
                self._publish_builder_diagnostics("websocket_connected")
                try:
                    # Verified Tabdeal public-feed protocol: plain-text symbol.
                    ws.send(self.symbol)
                    self._publish(worker_phase="connected_waiting_for_trade",
                                  websocket_connected=True, retry_attempt=attempt,
                                  last_error="")
                except Exception as exc:
                    socket_state["error"] = "subscribe: {}".format(type(exc).__name__)
                    ws.close()

            def on_message(ws, message):
                outcome = self.process_message(message)
                if outcome.get("accepted"):
                    watchdog.mark_valid_trade()
                elif outcome.get("reason") not in {
                    "non_trade_event", "symbol_mismatch", "stale_trade"
                }:
                    self._publish(last_rejected_message=outcome.get("reason", "invalid"))

            def on_error(ws, error):
                socket_state["error"] = "{}: {}".format(
                    type(error).__name__, str(error)[:120]
                )

            def on_close(ws, code, reason):
                self._publish(websocket_connected=False)

            app = None
            try:
                app = factory(
                    BROADCAST_URL, on_open=on_open, on_message=on_message,
                    on_error=on_error, on_close=on_close,
                )
                self._ws = app
                self._publish(worker_phase="connecting",
                              websocket_connected=False, retry_attempt=attempt)
                def run_socket():
                    app.run_forever(
                        sslopt=tabdeal_websocket_ssl_options(certifi.where()),
                        ping_interval=20, ping_timeout=10,
                    )

                socket_thread = threading.Thread(target=run_socket, daemon=True)
                socket_thread.start()

                # Keep the owning worker thread in control of the deadline.
                # This avoids timer-thread races and lets it close a stalled
                # socket even when the websocket library's run_forever blocks.
                if not handshake_complete.wait(self.handshake_timeout):
                    if not self.stop_event.is_set():
                        socket_state["error"] = "websocket_handshake_timeout"
                        self._publish(
                            worker_phase="reconnecting",
                            last_error="websocket_handshake_timeout",
                        )
                        try:
                            app.close()
                        except Exception:
                            pass

                while socket_thread.is_alive():
                    if self.stop_event.is_set():
                        try:
                            app.close()
                        except Exception:
                            pass
                        break
                    if socket_state["opened"] and watchdog.is_stale():
                        socket_state["error"] = "valid_trade_watchdog_timeout"
                        self._publish(last_error="valid_trade_watchdog_timeout")
                        try:
                            app.close()
                        except Exception:
                            pass
                        break
                    socket_thread.join(timeout=0.2)

                socket_thread.join(timeout=1.5)
            except Exception as exc:
                socket_state["error"] = "{}: {}".format(
                    type(exc).__name__, str(exc)[:120]
                )
            finally:
                self._ws = None
                self._publish(websocket_connected=False)
            if self.stop_event.is_set():
                break
            self._publish(worker_phase="reconnecting",
                          last_error=socket_state["error"] or "socket_closed")
            delay = reconnect_backoff_seconds(attempt)
            if self.stop_event.wait(delay):
                break
        self._publish(worker_phase="stopped", websocket_connected=False)
