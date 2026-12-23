"""Read-only public market-data ingestion, independent of paper execution.

This worker owns only a WebSocket subscription, a candle builder and durable
candle storage. It deliberately has no dependency on paper engines,
coordinators, signals, intents, account credentials or order APIs.
"""
import math
import re
import ssl
import socket
import threading
import certifi
import time

from android_tls import tabdeal_websocket_ssl_options_with_diagnostics
from candle_archive import count_closed_candles, record_closed_candles
from candle_history import save_candle_cache, validate_closed_candles
from market_candles import TradeCandleBuilder
from trade_stream_probe import (
    BROADCAST_URL,
    is_trade_timestamp_fresh,
    parse_trade_message,
)
from trade_stream_watchdog import (
    TradeStreamWatchdog, reconnect_attempt_after_session,
    reconnect_backoff_after_session,
)


_WS_CLOSE_LOCK = threading.RLock()
_WS_MISSING = object()

# Mobile networks can briefly delay control frames even while trade data flows.
# Keep transport heartbeat tolerant; the independent trade watchdog remains strict.
WS_PING_INTERVAL_SECONDS = 30
WS_PING_TIMEOUT_SECONDS = 20


def _is_certificate_verification_error(error):
    """Recognize TLS chain/hostname verification failures across Python builds."""
    return (
        isinstance(error, ssl.SSLCertVerificationError)
        or "CERTIFICATE_VERIFY_FAILED" in str(error).upper()
        or "CERTIFICATE VERIFY FAILED" in str(error).upper()
    )

def _certificate_verification_details(error):
    """Expose OpenSSL's verification code/message without weakening TLS."""
    code = getattr(error, "verify_code", None)
    message = getattr(error, "verify_message", None)
    return {
        "tls_verify_code": int(code) if isinstance(code, int) else None,
        "tls_verify_message": str(message or "")[:180],
    }


def _tls_health_fields(diagnostics):
    """Map the effective verified TLS trust store into read-only diagnostics."""
    return {
        "tls_trust_source": str(diagnostics.get("trust_source") or "unknown"),
        "tls_android_system_ca_count": int(diagnostics.get("android_system_ca_count", 0)),
        "tls_openssl_default_ca_count": int(diagnostics.get("openssl_default_ca_count", 0)),
        "tls_ca_bundle_sha256": str(diagnostics.get("ca_bundle_sha256") or ""),
        "tls_ca_cert_count": int(diagnostics.get("ca_cert_count", 0)),
        "tls_ca_crl_count": int(diagnostics.get("ca_crl_count", 0)),
        "tls_openssl_version": str(diagnostics.get("openssl_version") or ""),
        "tls_certificate_verification": str(diagnostics.get("certificate_verification") or "required"),
        "tls_hostname_verification": bool(diagnostics.get("hostname_verification", True)),
    }


def _safe_close_websocket(ws):
    """Interrupt an in-flight transport, then request WebSocketApp teardown.

    During TLS negotiation websocket-client may have assigned its raw socket
    while its WebSocket.connected flag is still false. Shutting down the raw
    transport first makes a pending TLS handshake unwind. For WebSocketApp,
    only clear keep_running here: run_forever's dispatcher still dereferences
    app.sock.sock, so calling app.close() from another thread can set app.sock
    to None while the dispatcher is active. run_forever owns wrapper teardown.
    """
    if ws is None:
        return False
    with _WS_CLOSE_LOCK:
        requested = False
        app_socket = getattr(ws, "sock", None)
        # WebSocketApp.sock is a websocket.WebSocket whose .sock is the raw
        # transport. The paper engine also uses websocket.WebSocket directly,
        # where .sock is already the raw transport. Handle both shapes so a
        # manual stop can interrupt TLS connect() before connected becomes true.
        transport_socket = getattr(app_socket, "sock", None)
        if (
            transport_socket is None
            and not hasattr(app_socket, "sock")
            and callable(getattr(app_socket, "shutdown", None))
            and callable(getattr(app_socket, "close", None))
        ):
            # A low-level raw socket has no nested .sock attribute. A
            # websocket.WebSocket wrapper does have .sock (which may be None)
            # and its shutdown() takes no arguments; never treat that wrapper
            # as the raw transport or pass SHUT_RDWR to its shutdown method.
            transport_socket = app_socket
        if transport_socket is not None:
            try:
                transport_socket.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError, RuntimeError):
                pass
            try:
                transport_socket.close()
                requested = True
            except (AttributeError, OSError, RuntimeError):
                pass
        # WebSocketApp.run_forever()'s dispatcher dereferences
        # app.sock.sock while its read loop is active. Calling WebSocketApp.close()
        # from a callback/other thread sets app.sock=None immediately and can
        # race that dispatcher, producing:
        # AttributeError: 'NoneType' object has no attribute 'sock'.
        # Keep the WebSocket wrapper object in place; closing its raw transport
        # interrupts TLS/read, and run_forever() performs wrapper teardown itself.
        is_websocket_app = (
            type(ws).__name__.endswith("WebSocketApp")
            and callable(getattr(ws, "run_forever", None))
        )
        if is_websocket_app:
            try:
                ws.keep_running = False
                requested = True
            except (AttributeError, RuntimeError):
                pass
            return requested
        try:
            close = getattr(ws, "close", None)
            if callable(close):
                close()
                requested = True
        except (AttributeError, OSError, RuntimeError):
            # Teardown may race with the socket thread; keep the stop request.
            pass
        return requested


class ReadOnlyMarketDataWorker:
    """Collect and persist verified candles; never evaluates or executes trades."""

    def __init__(
        self, symbol, archive_path, cache_path=None, stop_event=None,
        on_status=None, on_health=None, websocket_app_factory=None,
        clock=None, sleep=None, handshake_timeout=15.0,
        trade_silence_timeout=45.0,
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
        self.trade_watchdog = TradeStreamWatchdog(
            silence_timeout=trade_silence_timeout, clock=self.clock
        )
        self.builder = TradeCandleBuilder(self.symbol, max_candles=2000)
        self._lock = threading.RLock()
        # Serialize socket callbacks against the silence watchdog. Without this,
        # a late frame can refresh trade timestamps after the watchdog has already
        # decided to close the socket, leaving diagnostics falsely "fresh" while
        # websocket_connected is False.
        self._stream_state_lock = threading.RLock()
        self._ws = None
        self._event_listeners = []
        self._subscription_symbols = (self.symbol,)
        self._external_candle_persistence_owner = False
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
            "tls_trust_source": "not_initialized",
            "tls_android_system_ca_count": 0,
            "tls_openssl_default_ca_count": 0,
            "tls_ca_bundle_sha256": "",
            "tls_ca_cert_count": 0,
            "tls_ca_crl_count": 0,
            "tls_openssl_version": "",
            "tls_certificate_verification": "required",
            "tls_hostname_verification": True,
            "transport_route": "default_proxy_policy",
            "tls_last_failure": "",
            "tls_verify_code": None,
            "tls_verify_message": "",
            "symbol": self.symbol,
            "subscribed_symbols": [self.symbol],
            "websocket_connected": False,
            "received_messages": 0,
            "message_callback_count": 0,
            "last_message_received_at_ms": None,
            "last_frame_length": 0,
            "last_frame_preview": "",
            "last_frame_parse_result": "",
            "last_subscription_sent_at_ms": None,
            "last_subscription_symbols_sent": [],
            "websocket_ping_received": 0,
            "websocket_pong_received": 0,
            "websocket_ping_interval_seconds": WS_PING_INTERVAL_SECONDS,
            "websocket_ping_timeout_seconds": WS_PING_TIMEOUT_SECONDS,
            "last_ping_received_at_ms": None,
            "last_pong_received_at_ms": None,
            "valid_market_trades": 0,
            "valid_broadcast_trades": 0,
            "last_valid_broadcast_trade_at_ms": None,
            "last_valid_trade_at_ms": None,
            "last_trade_silence_seconds": None,
            "trade_silence_timeout_seconds": self.trade_watchdog.silence_timeout,
            "closed_candles": 0,
            "durable_candle_count": 0,
            "last_error": "",
            "last_socket_error": "",
            "stop_requested_reason": "",
            "worker_exit_reason": "",
            "worker_exit_at_ms": None,
            "last_close_code": None,
            "last_close_reason": "",
            "last_close_origin": "unknown",
            "last_disconnect_at_ms": None,
            "last_connected_at_ms": None,
            "last_reconnect_delay_seconds": None,
            "connection_attempts": 0,
            "successful_connections": 0,
            "live_orders": False,
            "paper_execution": False,
        }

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

    def add_event_listener(self, listener):
        """Subscribe to the exact socket lifecycle and raw frames owned by this worker."""
        if not callable(listener):
            raise TypeError("listener must be callable")
        with self._lock:
            if listener not in self._event_listeners:
                self._event_listeners.append(listener)
        return listener

    def remove_event_listener(self, listener):
        with self._lock:
            try:
                self._event_listeners.remove(listener)
                return True
            except ValueError:
                return False

    def _notify_stream_event(self, event, ws=None, message=None):
        with self._lock:
            listeners = tuple(self._event_listeners)
        for listener in listeners:
            try:
                listener(event, ws, message)
            except Exception:
                # A consumer must not be able to kill the sole market socket.
                continue

    def _process_socket_message(self, socket_state, ws, message):
        """Process frames atomically with the watchdog's stale/close decision."""
        with self._stream_state_lock:
            if socket_state.get("closing") or self.stop_event.is_set():
                return {"accepted": False, "reason": "socket_closing"}
            # Record callback delivery before notifying consumers. This makes
            # "socket open but no messages" distinguishable from a consumer
            # callback that blocks before the normal parser increments counters.
            if isinstance(message, bytes):
                preview = message[:180].decode("utf-8", errors="replace")
                frame_length = len(message)
            else:
                preview = str(message)[:180]
                frame_length = len(str(message))
            self._publish(
                received_messages=self.status()["received_messages"] + 1,
                message_callback_count=self.status()["message_callback_count"] + 1,
                last_message_received_at_ms=int(time.time() * 1000),
                last_frame_length=frame_length,
                last_frame_preview=preview,
            )
            self._notify_stream_event("message", ws=ws, message=message)
            outcome = self.process_message(message, _count_received=False)
            self._publish(last_frame_parse_result=outcome.get("reason", "accepted"))
            return outcome

    def _begin_stale_socket_close(self, socket_state):
        """Claim a stale close only if no validated trade arrived first."""
        with self._stream_state_lock:
            if socket_state.get("closing") or not self.trade_watchdog.is_stale():
                return None
            socket_state["closing"] = True
            return self.trade_watchdog.seconds_since_valid_trade()

    def _mark_socket_closing(self, socket_state):
        """Prevent any later callback from refreshing a socket after close."""
        with self._stream_state_lock:
            socket_state["closing"] = True

    def set_external_candle_consumer(self, enabled=True):
        """Keep diagnostic candles local; delegate durable writes to the paper engine."""
        with self._lock:
            self._external_candle_persistence_owner = bool(enabled)
        return self._external_candle_persistence_owner

    def set_subscription_symbols(self, symbols):
        """Expand the worker-owned broadcast subscription without opening another socket."""
        normalized = []
        for value in symbols or ():
            if not isinstance(value, str):
                raise ValueError("subscription symbols must be strings")
            value = value.strip().upper()
            if not re.fullmatch(r"[A-Z0-9]+_USDT", value):
                raise ValueError("invalid broadcast symbol: " + value[:40])
            if value not in normalized:
                normalized.append(value)
        if self.symbol not in normalized:
            normalized.insert(0, self.symbol)
        if len(normalized) > 5:
            raise ValueError("at most five broadcast symbols may share one socket")
        with self._lock:
            previous = set(self._subscription_symbols)
            self._subscription_symbols = tuple(normalized)
            ws = self._ws if self._health.get("websocket_connected") else None
            self._health["subscribed_symbols"] = list(self._subscription_symbols)
        # Tabdeal's verified protocol uses one plain-text symbol per subscription.
        # Send only newly added symbols; reconnects subscribe the full current set.
        if ws is not None:
            for value in normalized:
                if value not in previous:
                    ws.send(value)
        return list(normalized)

    def _publish_builder_diagnostics(self, finalize_reason=None):
        """Expose why the read-only candle window grows, pauses, or resets."""
        snapshot = self.builder.status()
        current = self.builder.current
        values = {
            "closed_candles": snapshot["closed_candles"],
            "builder_ready": snapshot["ready"],
            # Separate cached/archived bars from the closed bars that may
            # currently enter the analysis warm-up. The startup partial bar
            # must not be counted as usable analysis history.
            "builder_analysis_usable_closed_candles": (
                0 if snapshot["discard_next_close"]
                else snapshot["usable_closed_candles"]
            ),
            "builder_analysis_required_candles": snapshot["analysis_required_candles"],
            "builder_contiguous_closed_candles": snapshot["contiguous_closed_candles"],
            "builder_fresh_contiguous_required": snapshot["fresh_contiguous_required"],
            "builder_discard_next_close": snapshot["discard_next_close"],
            "builder_ready_blockers": list(snapshot["ready_blockers"]),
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
        self._publish(
            closed_candles=closed_count,
            durable_candle_count=durable_count,
            builder_ready=builder_ready,
            startup_restored_closed_candles=closed_count,
            startup_latest_closed_open_time_ms=latest_closed,
            latest_closed_open_time_ms=latest_closed,
        )
        # Publish the full readiness breakdown immediately, including when
        # only restored cache exists and no live trade has arrived yet.
        return self._publish_builder_diagnostics()

    def close(self):
        """Compatibility close hook for the shared paper-engine consumer."""
        return self.stop(reason="paper_engine_requested_close")

    def stop(self, reason="manual_stop"):
        """Request shutdown even if the final durable candle flush fails."""
        flush_error = None
        try:
            self.flush_closed_candles()
        except Exception as exc:
            flush_error = exc
        self._publish(stop_requested_reason=str(reason or "manual_stop")[:80])
        if flush_error is not None:
            # A storage failure must never leave a live socket/worker running
            # after an explicit stop. Preserve the error in diagnostics while
            # still cancelling the worker and its underlying transport.
            self._publish(
                last_error="stop_flush_failed: {}".format(type(flush_error).__name__)
            )
        self.stop_event.set()
        ws = self._ws
        if ws is not None:
            try:
                _safe_close_websocket(ws)
            except Exception:
                pass
        return True

    def process_message(self, message, now_ms=None, _count_received=True):
        """Validate broadcast liveness for every subscribed market; build only the primary symbol."""
        received_at_ms = int(time.time() * 1000)
        if _count_received:
            self._publish(
                received_messages=self.status()["received_messages"] + 1,
                last_message_received_at_ms=received_at_ms,
            )
        parsed = parse_trade_message(message)
        if not parsed.get("ok"):
            return {"accepted": False, "reason": parsed.get("reason", "invalid_message")}
        with self._lock:
            subscribed_symbols = tuple(self._subscription_symbols)
        event_symbol = parsed.get("symbol")
        if event_symbol not in subscribed_symbols:
            return {"accepted": False, "reason": "symbol_mismatch"}
        if not is_trade_timestamp_fresh(parsed.get("timestamp_ms"), now_ms=now_ms):
            return {"accepted": False, "reason": "stale_trade"}

        # Any fresh subscribed market trade proves the shared broadcast is alive.
        # This matters when the selected market is quiet but a managed secondary
        # position is still receiving protective ticks.
        self.trade_watchdog.mark_valid_trade()
        with self._lock:
            self._publish(
                valid_broadcast_trades=self._health.get("valid_broadcast_trades", 0) + 1,
                last_valid_broadcast_trade_at_ms=received_at_ms,
            )
        if event_symbol != self.symbol:
            return {"accepted": False, "reason": "symbol_mismatch"}

        with self._lock:
            external_consumer = self._external_candle_persistence_owner
            if external_consumer:
                # The paper coordinator is now the sole owner of this shared
                # builder. The raw frame was already queued to it above; do not
                # race it by adding the same selected-symbol trade a second time.
                self._publish(
                    valid_market_trades=self._health["valid_market_trades"] + 1,
                    last_trade_timestamp_ms=parsed["timestamp_ms"],
                    last_valid_trade_at_ms=received_at_ms,
                )
                result = {"accepted": True, "reason": "delegated_to_external_consumer"}
                finalized = {"finalized": False, "reason": "external_consumer_owns_builder"}
                candle_closed = False
            else:
                previous_latest_closed = (
                    self.builder.closed[-1][0] if self.builder.closed else None
                )
                result = self.builder.add_trade(parsed)
                if not result.get("accepted"):
                    return result
                self._publish(
                    valid_market_trades=self._health["valid_market_trades"] + 1,
                    last_trade_timestamp_ms=parsed["timestamp_ms"],
                    last_valid_trade_at_ms=received_at_ms,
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
        finalize_reason = finalized.get("reason")
        if candle_closed and not finalized.get("finalized"):
            finalize_reason = "closed_on_bucket_rollover"
        self._publish_builder_diagnostics(finalize_reason)
        return {
            "accepted": True, "builder": result, "finalized": finalized,
            "candle_closed": candle_closed,
            "delegated_to_external_consumer": external_consumer,
        }

    def flush_closed_candles(self):
        """Persist only when this worker owns durable candle writes."""
        with self._lock:
            if self._external_candle_persistence_owner:
                return 0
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
            reason = "websocket_import_failed: {}".format(type(exc).__name__)
            self._publish(
                worker_phase="unavailable",
                last_error="websocket_import: {}".format(type(exc).__name__),
                worker_exit_reason=reason,
                worker_exit_at_ms=int(time.time() * 1000),
            )
            return

        factory = self.websocket_app_factory or websocket.WebSocketApp
        attempt = 0
        connected_once = False
        while not self.stop_event.is_set():
            attempt += 1
            socket_state = {"opened": False, "opened_at_monotonic": None, "error": None}
            handshake_complete = threading.Event()

            def on_open(ws):
                nonlocal connected_once
                with self._stream_state_lock:
                    if socket_state.get("closing"):
                        return
                    self.trade_watchdog.connected()
                if connected_once:
                    self.builder.reset_after_reconnect()
                connected_once = True
                socket_state["opened"] = True
                socket_state["opened_at_monotonic"] = time.monotonic()
                handshake_complete.set()
                self._ws = ws
                now_ms = int(time.time() * 1000)
                with self._lock:
                    successful_connections = int(self._health.get("successful_connections", 0)) + 1
                self._publish(
                    last_connected_at_ms=now_ms,
                    successful_connections=successful_connections,
                    websocket_connected=True,
                )
                self._publish_builder_diagnostics("websocket_connected")
                try:
                    # One worker-owned socket carries every required market.
                    # Subscribe each symbol with the verified plain-text protocol.
                    sent_symbols = set()
                    while True:
                        with self._lock:
                            subscription_symbols = tuple(self._subscription_symbols)
                        pending_symbols = [
                            value for value in subscription_symbols
                            if value not in sent_symbols
                        ]
                        if not pending_symbols:
                            break
                        for subscribed_symbol in pending_symbols:
                            ws.send(subscribed_symbol)
                            sent_symbols.add(subscribed_symbol)
                    sent_at_ms = int(time.time() * 1000)
                    self._publish(
                        subscribed_symbols=list(sent_symbols),
                        last_subscription_sent_at_ms=sent_at_ms,
                        last_subscription_symbols_sent=list(sent_symbols),
                        worker_phase="connected_waiting_for_trade",
                        websocket_connected=True, retry_attempt=attempt,
                        last_error="",
                    )
                    self._notify_stream_event("open", ws=ws)
                except Exception as exc:
                    socket_state["error"] = "subscribe: {}".format(type(exc).__name__)
                    _safe_close_websocket(ws)

            def on_message(ws, message):
                # Fan out and validate under the same lock used by the watchdog.
                # A frame arriving after a stale-close decision must not make the
                # disconnected socket appear to have fresh market data.
                outcome = self._process_socket_message(socket_state, ws, message)
                if (not outcome.get("accepted")
                        and outcome.get("reason") not in {
                            "non_trade_event", "symbol_mismatch", "stale_trade"
                        }):
                    self._publish(last_rejected_message=outcome.get("reason", "invalid"))

            def on_error(ws, error):
                socket_state["error"] = "{}: {}".format(
                    type(error).__name__, str(error)[:160]
                )
                # Certificate verification failures must not trigger a route
                # change: they identify a trust-chain/peer-certificate problem,
                # not a broken proxy. Keep the default route that has already
                # connected successfully on this Android device. Only non-TLS
                # transport errors may try the direct route; verification stays
                # mandatory on every attempt.
                certificate_failure = _is_certificate_verification_error(error)
                # Only change proxy route when the connection failed before
                # on_open. An EOF/reset on an already-established socket is a
                # transient stream failure, not evidence that the proxy is bad.
                current_route = self.status().get("transport_route") or "default_proxy_policy"
                self._publish(
                    transport_route=(
                        "default_proxy_policy" if certificate_failure
                        else (current_route if socket_state["opened"] else "direct_no_proxy_retry")
                    ),
                    transport_route_reason=(
                        "certificate_verification" if certificate_failure
                        else ("established_socket_transport_error" if socket_state["opened"]
                              else "websocket_transport_error")
                    ),
                    **(
                        {"tls_last_failure": "certificate_verification",
                         **_certificate_verification_details(error)}
                        if certificate_failure else {}
                    )
                )
                self._publish(
                    worker_phase="reconnecting",
                    websocket_connected=False,
                    last_error=socket_state["error"],
                    last_socket_error=socket_state["error"],
                )
                # Network/VPN changes commonly surface as SSL or reset errors
                # while the socket thread is still alive. Close it immediately
                # so the outer loop can establish a fresh tunnel-bound socket.
                try:
                    _safe_close_websocket(ws)
                except Exception:
                    pass

            def on_ping(ws, message):
                with self._stream_state_lock:
                    if socket_state.get("closing"):
                        return
                    self._publish(
                        websocket_ping_received=self.status()["websocket_ping_received"] + 1,
                        last_ping_received_at_ms=int(time.time() * 1000),
                    )

            def on_pong(ws, message):
                with self._stream_state_lock:
                    if socket_state.get("closing"):
                        return
                    self._publish(
                        websocket_pong_received=self.status()["websocket_pong_received"] + 1,
                        last_pong_received_at_ms=int(time.time() * 1000),
                    )

            def on_close(ws, code, reason):
                close_reason = str(reason or "")[:160]
                # Mark this socket closed before publishing or notifying consumers.
                # websocket-client may deliver callbacks on different threads; a
                # late on_message must never refresh trade freshness after on_close.
                self._mark_socket_closing(socket_state)
                close_origin = (
                    "local_stop" if self.stop_event.is_set()
                    else "peer_close_frame" if code is not None
                    else "transport_closed_without_close_frame"
                )
                self._publish(
                    websocket_connected=False,
                    last_close_code=code,
                    last_close_reason=close_reason,
                    last_close_origin=close_origin,
                    last_disconnect_at_ms=int(time.time() * 1000),
                )
                self._notify_stream_event(
                    "close", ws=ws,
                    message={"code": code, "reason": close_reason},
                )

            app = None
            try:
                app = factory(
                    BROADCAST_URL, on_open=on_open, on_message=on_message,
                    on_error=on_error, on_close=on_close,
                    on_ping=on_ping, on_pong=on_pong,
                )
                self._ws = app
                self._publish(
                    worker_phase="connecting",
                    websocket_connected=False,
                    retry_attempt=attempt,
                    connection_attempts=attempt,
                )
                ssl_options, tls_diagnostics = tabdeal_websocket_ssl_options_with_diagnostics(
                    certifi.where()
                )
                self._publish(**_tls_health_fields(tls_diagnostics))

                def run_socket():
                    run_options = {
                        "sslopt": ssl_options,
                        "ping_interval": 30,
                        "ping_timeout": 20,
                    }
                    if self.status().get("transport_route") == "direct_no_proxy_retry":
                        run_options["http_no_proxy"] = ["api1.tabdeal.org"]
                    try:
                        app.run_forever(**run_options)
                    except Exception as exc:
                        # Some websocket-client/Python combinations raise from
                        # the socket thread without reliably delivering on_error.
                        # Capture the exception here so the outer reconnect loop
                        # can select direct-no-proxy on the next attempt.
                        socket_state["error"] = "{}: {}".format(
                            type(exc).__name__, str(exc)[:160]
                        )
                        certificate_failure = _is_certificate_verification_error(exc)
                        current_route = self.status().get("transport_route") or "default_proxy_policy"
                        self._publish(
                            transport_route=(
                                "default_proxy_policy" if certificate_failure
                                else (current_route if socket_state["opened"] else "direct_no_proxy_retry")
                            ),
                            transport_route_reason=(
                                "certificate_verification" if certificate_failure
                                else ("established_socket_thread_exception" if socket_state["opened"]
                                      else "socket_thread_exception")
                            ),
                            last_error=socket_state["error"],
                            last_socket_error=socket_state["error"],
                            **(
                                {"tls_last_failure": "certificate_verification",
                                 **_certificate_verification_details(exc)}
                                if certificate_failure else {}
                            )
                        )

                socket_thread = threading.Thread(target=run_socket, daemon=True)
                socket_thread.start()

                # Distinguish a genuinely stalled handshake from a socket
                # that failed and returned early (for example TLS/SSL EOF or
                # HTTP 502). Waiting on the event alone masks those real errors
                # by reporting a false handshake timeout after the full deadline.
                handshake_deadline = time.monotonic() + self.handshake_timeout
                while (
                    not handshake_complete.is_set()
                    and socket_thread.is_alive()
                    and not self.stop_event.is_set()
                ):
                    remaining = handshake_deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    handshake_complete.wait(min(0.1, remaining))

                if (
                    not handshake_complete.is_set()
                    and not self.stop_event.is_set()
                ):
                    if socket_thread.is_alive():
                        socket_state["error"] = "websocket_handshake_timeout"
                    else:
                        socket_state["error"] = (
                            socket_state["error"] or "websocket_closed_before_handshake"
                        )
                    certificate_failure = _is_certificate_verification_error(
                        socket_state.get("error") or ""
                    )
                    self._publish(
                        worker_phase="reconnecting",
                        transport_route=(
                            "default_proxy_policy" if certificate_failure
                            else "direct_no_proxy_retry"
                        ),
                        transport_route_reason=(
                            "certificate_verification" if certificate_failure
                            else "websocket_handshake_timeout"
                        ),
                        last_error=socket_state["error"],
                        last_socket_error=socket_state["error"],
                    )
                    if socket_thread.is_alive():
                        try:
                            _safe_close_websocket(app)
                        except Exception:
                            pass

                while socket_thread.is_alive():
                    # Trade silence is not proof of a dead WebSocket transport.
                    # A quiet selected market (or a temporary broadcast lull) can
                    # exceed the market-data watchdog while ping/pong is still
                    # healthy. websocket-client already enforces transport liveness
                    # with ping_interval/ping_timeout; only its transport callbacks
                    # should cause reconnects. Keep the socket open, expose the
                    # stale-trade age, and let candle/trading freshness gates remain
                    # fail-closed until fresh, contiguous candles arrive.
                    silence_seconds = self.trade_watchdog.seconds_since_valid_trade()
                    if (
                        silence_seconds is not None
                        and silence_seconds >= self.trade_watchdog.silence_timeout
                        and not socket_state.get("trade_silence_reported")
                    ):
                        socket_state["trade_silence_reported"] = True
                        self._publish(
                            worker_phase="connected_waiting_for_trade",
                            websocket_connected=True,
                            last_trade_silence_seconds=silence_seconds,
                            market_data_silence_warning=True,
                        )
                    if self.stop_event.is_set():
                        try:
                            _safe_close_websocket(app)
                        except Exception:
                            pass
                        break
                    socket_thread.join(timeout=0.2)

                socket_thread.join(timeout=1.5)
                opened_at = socket_state.get("opened_at_monotonic")
                if opened_at is not None and not socket_thread.is_alive():
                    session_seconds = max(0.0, time.monotonic() - opened_at)
                    reset_attempt = reconnect_attempt_after_session(
                        attempt, session_seconds
                    )
                    healthy_session = reset_attempt == 0
                    self._publish(
                        last_connection_uptime_seconds=round(session_seconds, 3),
                        reconnect_backoff_reset_after_healthy_session=healthy_session,
                    )
                    if healthy_session:
                        # The server may deliberately close a healthy stream
                        # (for example close code 1000 / "please reconnect").
                        # Such a rotation is not a consecutive transport failure.
                        attempt = 0
            except Exception as exc:
                socket_state["error"] = "{}: {}".format(
                    type(exc).__name__, str(exc)[:160]
                )
                certificate_failure = _is_certificate_verification_error(exc)
                current_route = self.status().get("transport_route") or "default_proxy_policy"
                self._publish(
                    # Never bypass a configured proxy because certificate
                    # validation failed. A route change cannot repair an
                    # untrusted/expired/mismatched peer certificate.
                    transport_route=(
                        current_route if certificate_failure else "direct_no_proxy_retry"
                    ),
                    transport_route_reason=(
                        "certificate_verification" if certificate_failure
                        else "worker_transport_exception"
                    ),
                    last_error=socket_state["error"],
                    last_socket_error=socket_state["error"],
                    **(
                        {"tls_last_failure": "certificate_verification",
                         **_certificate_verification_details(exc)}
                        if certificate_failure else {}
                    )
                )
            finally:
                self._mark_socket_closing(socket_state)
                self._ws = None
                self._publish(websocket_connected=False)
            if self.stop_event.is_set():
                break
            self._publish(worker_phase="reconnecting",
                          last_error=socket_state["error"] or "socket_closed")
            delay = reconnect_backoff_after_session(attempt)
            self._publish(
                last_reconnect_delay_seconds=delay,
                last_socket_error=socket_state["error"] or self.status().get("last_socket_error", ""),
            )
            if self.stop_event.wait(delay):
                break
        stop_reason = self.status().get("stop_requested_reason") or "stop_event_set"
        self._publish(
            worker_phase="stopped",
            websocket_connected=False,
            worker_exit_reason=stop_reason,
            worker_exit_at_ms=int(time.time() * 1000),
        )
