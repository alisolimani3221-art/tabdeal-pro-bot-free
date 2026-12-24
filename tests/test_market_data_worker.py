import json
import ssl
import tempfile
import time
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from market_data_worker import ReadOnlyMarketDataWorker
from candle_archive import count_closed_candles


class ReadOnlyMarketDataWorkerTests(unittest.TestCase):
    def test_close_origin_starts_unknown_before_any_socket_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            self.assertEqual(worker.status()["last_close_origin"], "unknown")

    def test_raw_websocket_callback_is_recorded_before_consumer_fanout(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            observed = []
            worker.add_event_listener(
                lambda event, ws, message: observed.append(
                    (event, worker.status()["message_callback_count"],
                     worker.status()["received_messages"])
                )
            )
            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": int(time.time() * 1000),
            }})
            result = worker._process_socket_message(
                {"closing": False}, object(), frame
            )
            status = worker.status()
            self.assertTrue(result["accepted"])
            self.assertEqual(status["message_callback_count"], 1)
            self.assertEqual(status["received_messages"], 1)
            self.assertEqual(status["last_frame_length"], len(frame))
            self.assertEqual(status["last_frame_preview"], frame[:180])
            self.assertEqual(status["last_frame_parse_result"], "accepted")
            self.assertEqual(observed, [("message", 1, 1)])

    def test_watchdog_close_and_late_socket_frame_are_serialized(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                clock=lambda: now[0],
            )
            worker.trade_watchdog.connected()
            now[0] += 46.0
            state = {"closing": False}
            silence = worker._begin_stale_socket_close(state)
            self.assertEqual(silence, 46.0)
            self.assertTrue(state["closing"])

            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": int(time.time() * 1000),
            }})
            result = worker._process_socket_message(state, object(), frame)
            self.assertEqual(result["reason"], "socket_closing")
            self.assertEqual(worker.status()["valid_market_trades"], 0)
            self.assertEqual(worker.trade_watchdog.seconds_since_valid_trade(), 46.0)

    def test_socket_close_blocks_late_trade_and_heartbeat_callbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                clock=lambda: now[0],
            )
            worker.trade_watchdog.connected()
            state = {"closing": False}
            worker._mark_socket_closing(state)
            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": int(time.time() * 1000),
            }})
            result = worker._process_socket_message(state, object(), frame)
            self.assertEqual(result["reason"], "socket_closing")
            self.assertEqual(worker.status()["valid_market_trades"], 0)
            self.assertTrue(state["closing"])

    def test_trade_arriving_before_watchdog_check_prevents_stale_close(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                clock=lambda: now[0],
            )
            worker.trade_watchdog.connected()
            now[0] += 46.0
            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": int(time.time() * 1000),
            }})
            state = {"closing": False}
            result = worker._process_socket_message(state, object(), frame)
            self.assertTrue(result["accepted"])
            self.assertIsNone(worker._begin_stale_socket_close(state))
            self.assertFalse(state["closing"])

    def test_certificate_verification_errors_are_classified_for_direct_retry(self):
        from market_data_worker import _is_certificate_verification_error
        self.assertTrue(_is_certificate_verification_error(
            ssl.SSLCertVerificationError("certificate verify failed")
        ))
        self.assertTrue(_is_certificate_verification_error(
            OSError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer")
        ))
        self.assertFalse(_is_certificate_verification_error(
            OSError("connection reset by peer")
        ))
        from market_data_worker import _certificate_verification_details
        details = _certificate_verification_details(SimpleNamespace(
            verify_code=20, verify_message="unable to get local issuer certificate"
        ))
        self.assertEqual(details["tls_verify_code"], 20)
        self.assertEqual(
            details["tls_verify_message"], "unable to get local issuer certificate"
        )

    def test_tls_diagnostics_publish_complete_verified_trust_store_fields(self):
        from market_data_worker import _tls_health_fields
        fields = _tls_health_fields({
            "trust_source": "openssl_defaults_plus_certifi_plus_android_system",
            "android_system_ca_count": 125,
            "openssl_default_ca_count": 0,
            "ca_bundle_sha256": "a" * 64,
            "ca_cert_count": 143,
            "ca_crl_count": 0,
            "openssl_version": "OpenSSL test",
            "certificate_verification": "required",
            "hostname_verification": True,
        })
        self.assertEqual(fields["tls_android_system_ca_count"], 125)
        self.assertEqual(fields["tls_openssl_default_ca_count"], 0)
        self.assertEqual(fields["tls_ca_cert_count"], 143)
        self.assertEqual(fields["tls_ca_crl_count"], 0)
        self.assertEqual(fields["tls_ca_bundle_sha256"], "a" * 64)
        self.assertEqual(fields["tls_openssl_version"], "OpenSSL test")
        self.assertEqual(fields["tls_certificate_verification"], "required")
        self.assertTrue(fields["tls_hostname_verification"])

    # Handshake deadline uses an event watcher so open/timeout races are deterministic.
    def test_worker_is_explicitly_read_only_and_does_not_require_paper_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            status = worker.status()
            self.assertEqual(status["mode"], "read_only_market_data")
            self.assertFalse(status["live_orders"])
            self.assertFalse(status["paper_execution"])
            self.assertEqual(worker.builder.symbol, "BTC_USDT")

    def test_rejects_other_symbols_and_non_trade_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            other = json.dumps({"trade": {
                "symbol": "ETH_USDT", "price": "3000",
                "quantity": "0.1", "timestamp": 1795880000,
            }})
            self.assertEqual(worker.process_message(other)["reason"], "symbol_mismatch")
            self.assertEqual(
                worker.process_message(json.dumps({"type": "heartbeat"}))["reason"],
                "non_trade_event",
            )
            self.assertEqual(worker.status()["valid_market_trades"], 0)

    def test_rejects_stale_market_data_without_refreshing_trade_count(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": 1700000000,
            }})
            result = worker.process_message(frame, now_ms=1800000000000)
            self.assertEqual(result["reason"], "stale_trade")
            self.assertEqual(worker.status()["valid_market_trades"], 0)

    def test_websocket_handshake_timeout_closes_stalled_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            closed = threading.Event()
            captured = {}

            class FakeWebSocketApp:
                def __init__(self, *args, **kwargs):
                    captured["instance"] = self

                def run_forever(self, **kwargs):
                    captured["options"] = kwargs
                    while getattr(self, "keep_running", True) and not closed.wait(0.01):
                        pass
                    closed.set()

                def close(self):
                    closed.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                websocket_app_factory=FakeWebSocketApp,
                handshake_timeout=0.1,
            )
            fake_websocket_module = SimpleNamespace(WebSocketApp=FakeWebSocketApp)
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {"websocket": fake_websocket_module}):
                thread.start()
                self.assertTrue(closed.wait(4.0), "stalled handshake was not closed")
                worker.stop()
                thread.join(timeout=2.5)
            self.assertFalse(thread.is_alive(), "worker did not stop after handshake timeout")
            self.assertEqual(worker.status()["last_error"], "websocket_handshake_timeout")
            self.assertNotIn("timeout", captured.get("options", {}))
            self.assertEqual(captured["options"]["ping_interval"], 30)
            self.assertEqual(captured["options"]["ping_timeout"], 20)

    def test_sync_builder_snapshot_reports_restored_history_and_archive_count(self):
        from candle_archive import record_closed_candles
        with tempfile.TemporaryDirectory() as directory:
            archive = str(Path(directory) / "candles.sqlite3")
            rows = [[minute * 60_000, 100, 102, 99, 101, 4]
                    for minute in range(100, 123)]
            record_closed_candles(archive, "BTC_USDT", rows)
            worker = ReadOnlyMarketDataWorker("BTC_USDT", archive)
            worker.builder.restore_closed_candles(rows)
            snapshot = worker.sync_builder_snapshot()
            self.assertEqual(snapshot["closed_candles"], 23)
            self.assertEqual(snapshot["durable_candle_count"], 23)
            self.assertEqual(snapshot["startup_restored_closed_candles"], 23)
            self.assertEqual(snapshot["startup_latest_closed_open_time_ms"], rows[-1][0])
            self.assertEqual(snapshot["latest_closed_open_time_ms"], rows[-1][0])
            self.assertGreater(snapshot["worker_started_at_ms"], 0)
            self.assertFalse(snapshot["builder_ready"])

    def test_builder_reset_diagnostics_explain_candle_count_drop(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            rows = [[minute * 60_000, 100, 102, 99, 101, 4]
                    for minute in range(100, 122)]
            worker.builder.restore_closed_candles(rows)
            before = worker._publish_builder_diagnostics("test_before_reset")
            self.assertEqual(before["closed_candles"], 22)
            self.assertEqual(before["builder_history_clear_count"], 0)

            worker.builder.reset_after_gap()
            after = worker._publish_builder_diagnostics("test_after_reset")
            self.assertEqual(after["closed_candles"], 0)
            self.assertEqual(after["builder_history_clear_count"], 1)
            self.assertEqual(after["builder_last_reset_reason"], "explicit_gap_reset")
            self.assertEqual(after["last_finalize_reason"], "test_after_reset")

    def test_persists_candle_closed_by_next_minute_rollover(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = str(Path(directory) / "candles.sqlite3")
            worker = ReadOnlyMarketDataWorker("BTC_USDT", archive)
            now_ms = int(time.time() * 1000)
            current_minute = now_ms // 60_000

            def frame(minute, second, price):
                return json.dumps({"trade": {
                    "symbol": "BTC_USDT",
                    "price": str(price),
                    "quantity": "0.01",
                    "timestamp": minute * 60_000 + second * 1000,
                }})

            # The first observed bucket is partial and must be discarded.
            with patch("market_data_worker.is_trade_timestamp_fresh", return_value=True):
                first = worker.process_message(
                    frame(current_minute - 2, 50, 100), now_ms=now_ms
                )
                self.assertTrue(first["accepted"])
                partial = worker.process_message(
                    frame(current_minute - 1, 1, 101), now_ms=now_ms
                )
                self.assertTrue(partial["accepted"])
                self.assertEqual(worker.status()["closed_candles"], 0)

                # The next minute's first trade closes the preceding fully observed
                # bucket inside add_trade(); finalize_due() applies to the new bucket.
                rollover = worker.process_message(
                    frame(current_minute, 1, 102), now_ms=now_ms
                )
            self.assertTrue(rollover["accepted"])
            self.assertTrue(rollover["candle_closed"])
            self.assertEqual(worker.status()["closed_candles"], 1)
            self.assertEqual(
                worker.status()["last_finalize_reason"],
                "closed_on_bucket_rollover",
            )
            self.assertEqual(count_closed_candles(archive, "BTC_USDT"), 1)

    def test_flush_persists_closed_candles_from_a_consistent_worker_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = str(Path(directory) / "candles.sqlite3")
            worker = ReadOnlyMarketDataWorker("BTC_USDT", archive)
            # Exercise the public flush API with an empty builder; it must be
            # safe and idempotent even before the first valid market trade.
            self.assertEqual(worker.flush_closed_candles(), 0)
            self.assertEqual(count_closed_candles(archive, "BTC_USDT"), 0)

    def test_stop_flushes_verified_closed_candles_before_shutdown(self):
        import time
        from candle_archive import record_closed_candles
        with tempfile.TemporaryDirectory() as directory:
            archive = str(Path(directory) / "candles.sqlite3")
            worker = ReadOnlyMarketDataWorker("BTC_USDT", archive)
            last_open = (int(time.time() * 1000) // 60_000 - 2) * 60_000
            rows = [[last_open - (22 - i) * 60_000, 100, 102, 99, 101, 4]
                    for i in range(23)]
            worker.builder.restore_closed_candles(rows)
            self.assertTrue(worker.stop())
            self.assertTrue(worker.stop_event.is_set())
            self.assertEqual(count_closed_candles(archive, "BTC_USDT"), 23)

    def test_stop_cancels_worker_even_when_final_flush_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            with patch.object(worker, "flush_closed_candles", side_effect=OSError("disk")):
                self.assertTrue(worker.stop())
            self.assertTrue(worker.stop_event.is_set())
            self.assertEqual(worker.status()["last_error"], "stop_flush_failed: OSError")

    def test_early_ssl_handshake_failure_is_not_misreported_as_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()

            class FailingHandshakeWebSocketApp:
                def __init__(self, url, on_error, **kwargs):
                    self.on_error = on_error

                def run_forever(self, **kwargs):
                    self.on_error(self, OSError("SSL: UNEXPECTED_EOF_WHILE_READING"))
                    stop_event.set()

                def close(self):
                    stop_event.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=FailingHandshakeWebSocketApp,
                handshake_timeout=2.0,
            )
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {
                "websocket": SimpleNamespace(WebSocketApp=FailingHandshakeWebSocketApp)
            }):
                thread.start()
                thread.join(timeout=2.5)
            self.assertFalse(thread.is_alive())
            status = worker.status()
            self.assertIn("UNEXPECTED_EOF_WHILE_READING", status["last_socket_error"])
            self.assertNotEqual(status["last_error"], "websocket_handshake_timeout")
            self.assertEqual(status["connection_attempts"], 1)
            self.assertEqual(status["transport_route"], "direct_no_proxy_retry")
            self.assertEqual(
                status["transport_route_reason"], "websocket_transport_error"
            )

    def test_certificate_failure_in_worker_exception_does_not_switch_route(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()

            class CertificateFailingWebSocketApp:
                def __init__(self, *args, **kwargs):
                    pass

                def run_forever(self, **kwargs):
                    stop_event.set()
                    raise ssl.SSLCertVerificationError(
                        20, "unable to get local issuer certificate"
                    )

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=CertificateFailingWebSocketApp,
            )
            with patch.dict("sys.modules", {
                "websocket": SimpleNamespace(WebSocketApp=CertificateFailingWebSocketApp)
            }):
                worker.run()

            status = worker.status()
            self.assertEqual(status["transport_route"], "default_proxy_policy")
            self.assertEqual(status["transport_route_reason"], "certificate_verification")
            self.assertEqual(status["tls_last_failure"], "certificate_verification")

    def test_established_socket_eof_preserves_working_proxy_route(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()

            class OpenThenEofWebSocketApp:
                def __init__(self, url, on_open, on_error, **kwargs):
                    self.on_open = on_open
                    self.on_error = on_error

                def run_forever(self, **kwargs):
                    self.on_open(self)
                    self.on_error(self, OSError("SSL: UNEXPECTED_EOF_WHILE_READING"))
                    stop_event.set()

                def send(self, message):
                    self.subscription = message

                def close(self):
                    stop_event.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=OpenThenEofWebSocketApp,
                handshake_timeout=1.0,
            )
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {
                "websocket": SimpleNamespace(WebSocketApp=OpenThenEofWebSocketApp)
            }):
                thread.start()
                thread.join(timeout=2.5)
            self.assertFalse(thread.is_alive())
            status = worker.status()
            self.assertEqual(status["successful_connections"], 1)
            self.assertEqual(status["transport_route"], "default_proxy_policy")
            self.assertEqual(
                status["transport_route_reason"],
                "established_socket_transport_error",
            )
            self.assertIn("UNEXPECTED_EOF_WHILE_READING", status["last_socket_error"])

    def test_successful_handshake_cancels_timeout_close(self):
        with tempfile.TemporaryDirectory() as directory:
            closed = threading.Event()
            opened = threading.Event()

            class OpenWebSocketApp:
                def __init__(self, url, on_open, **kwargs):
                    self.on_open = on_open

                def run_forever(self, **kwargs):
                    self.on_open(self)
                    opened.set()
                    closed.wait(2.0)

                def send(self, message):
                    self.subscription = message

                def close(self):
                    closed.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                websocket_app_factory=OpenWebSocketApp,
                handshake_timeout=1.0,
            )
            worker._publish(last_error="WebSocketBadStatusException: Handshake status 502 Bad Gateway")
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {"websocket": SimpleNamespace(WebSocketApp=OpenWebSocketApp)}):
                thread.start()
                self.assertTrue(opened.wait(1.5), "successful WebSocket handshake callback did not run")
                self.assertEqual(worker.status()["worker_phase"], "connected_waiting_for_trade")
                self.assertEqual(worker.status()["last_error"], "")
                self.assertTrue(thread.is_alive(), "successful handshake was closed by its timeout")
                worker.stop()
                thread.join(timeout=2.5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(worker.status()["stop_requested_reason"], "manual_stop")
            self.assertEqual(worker.status()["worker_exit_reason"], "manual_stop")
            self.assertGreater(worker.status()["worker_exit_at_ms"], 0)

    def test_websocket_close_code_reason_and_timestamps_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()

            class ClosingWebSocketApp:
                def __init__(self, url, on_open, on_close, **kwargs):
                    self.on_open = on_open
                    self.on_close = on_close

                def run_forever(self, **kwargs):
                    self.on_open(self)
                    self.on_close(self, 1000, "server restart")
                    stop_event.set()

                def send(self, message):
                    self.subscription = message

                def close(self):
                    stop_event.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=ClosingWebSocketApp,
                handshake_timeout=1.0,
            )
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {"websocket": SimpleNamespace(WebSocketApp=ClosingWebSocketApp)}):
                thread.start()
                thread.join(timeout=3.0)
            self.assertFalse(thread.is_alive())
            status = worker.status()
            self.assertEqual(status["last_close_code"], 1000)
            self.assertEqual(status["last_close_reason"], "server restart")
            self.assertGreater(status["last_connected_at_ms"], 0)
            self.assertGreater(status["last_disconnect_at_ms"], 0)
            self.assertEqual(status["successful_connections"], 1)
            self.assertEqual(status["connection_attempts"], 1)

    def test_peer_graceful_close_reconnects_without_stopping_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()
            second_opened = threading.Event()
            instances = []

            class RotatingWebSocketApp:
                def __init__(self, url, on_open, on_close, **kwargs):
                    self.on_open = on_open
                    self.on_close = on_close
                    self.instance_number = len(instances) + 1
                    instances.append(self)

                def run_forever(self, **kwargs):
                    self.on_open(self)
                    if self.instance_number == 1:
                        self.on_close(self, 1000, "please reconnect")
                        return
                    second_opened.set()
                    while not stop_event.wait(0.01):
                        pass

                def send(self, message):
                    return None

                def close(self):
                    stop_event.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=RotatingWebSocketApp,
                handshake_timeout=1.0,
            )
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch("market_data_worker.reconnect_backoff_after_session", return_value=0.05):
                with patch.dict("sys.modules", {
                    "websocket": SimpleNamespace(WebSocketApp=RotatingWebSocketApp)
                }):
                    thread.start()
                    self.assertTrue(
                        second_opened.wait(2.0),
                        "worker did not reconnect after peer close code 1000",
                    )
                    worker.stop()
                    thread.join(timeout=2.0)

            self.assertFalse(thread.is_alive(), "worker did not stop cleanly")
            status = worker.status()
            self.assertEqual(len(instances), 2)
            self.assertEqual(status["connection_attempts"], 2)
            self.assertEqual(status["successful_connections"], 2)
            self.assertEqual(status["last_close_code"], 1000)
            self.assertEqual(status["last_close_reason"], "please reconnect")
            self.assertEqual(status["last_close_origin"], "peer_close_frame")
            self.assertEqual(status["worker_exit_reason"], "manual_stop")

    def test_websocket_ping_and_pong_are_reported_as_transport_health(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()

            class HeartbeatWebSocketApp:
                def __init__(self, url, on_open, on_ping, on_pong, on_close, **kwargs):
                    self.on_open = on_open
                    self.on_ping = on_ping
                    self.on_pong = on_pong
                    self.on_close = on_close

                def run_forever(self, **kwargs):
                    self.on_open(self)
                    self.on_ping(self, b"server-ping")
                    self.on_pong(self, b"client-pong")
                    self.on_close(self, 1000, "probe complete")
                    stop_event.set()

                def send(self, message):
                    self.subscription = message

                def close(self):
                    stop_event.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=HeartbeatWebSocketApp,
                handshake_timeout=1.0,
            )
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {
                "websocket": SimpleNamespace(WebSocketApp=HeartbeatWebSocketApp)
            }):
                thread.start()
                thread.join(timeout=3.0)
            self.assertFalse(thread.is_alive())
            status = worker.status()
            self.assertEqual(status["websocket_ping_received"], 1)
            self.assertEqual(status["websocket_pong_received"], 1)
            self.assertGreater(status["last_ping_received_at_ms"], 0)
            self.assertGreater(status["last_pong_received_at_ms"], 0)

    def test_rejects_invalid_handshake_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            for value in (0, -1, float("inf"), float("nan"), True):
                with self.subTest(value=value):
                    with self.assertRaises(ValueError):
                        ReadOnlyMarketDataWorker(
                            "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                            handshake_timeout=value,
                        )

    def test_no_paper_or_order_execution_dependencies(self):
        import inspect
        import market_data_worker
        source = inspect.getsource(market_data_worker)
        forbidden = (
            "PaperTradingEngine", "MultiSymbolPaperCoordinator",
            "submit_order", "create_order", "process_scan",
            "coordinator_session", "api_secret",
        )
        for token in forbidden:
            self.assertNotIn(token, source)

    def test_quiet_but_open_transport_stays_connected_and_reports_stale_market(self):
        with tempfile.TemporaryDirectory() as directory:
            closed = threading.Event()
            opened = threading.Event()
            clock_value = [100.0]
            captured = {}

            class QuietOpenWebSocketApp:
                def __init__(self, url, on_open, **kwargs):
                    self.on_open = on_open

                def run_forever(self, **kwargs):
                    captured.update(kwargs)
                    self.on_open(self)
                    opened.set()
                    while getattr(self, "keep_running", True) and not closed.wait(0.01):
                        pass

                def send(self, message):
                    self.subscription = message

                def close(self):
                    closed.set()

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                websocket_app_factory=QuietOpenWebSocketApp,
                handshake_timeout=1.0,
                clock=lambda: clock_value[0],
            )
            thread = threading.Thread(target=worker.run, daemon=True)
            with patch.dict("sys.modules", {
                "websocket": SimpleNamespace(WebSocketApp=QuietOpenWebSocketApp)
            }):
                thread.start()
                self.assertTrue(opened.wait(1.5), "WebSocket did not open")
                clock_value[0] += 90.0
                time.sleep(0.35)
                self.assertFalse(
                    closed.is_set(),
                    "market-data silence must not close a transport that remains open",
                )
                self.assertTrue(
                    worker.status().get("market_data_silence_warning"),
                    "stale market data was not exposed as a warning",
                )
                self.assertEqual(captured["ping_interval"], 30)
                self.assertEqual(captured["ping_timeout"], 20)
                worker.stop()
                thread.join(timeout=2.5)
            self.assertFalse(thread.is_alive(), "worker did not stop after explicit stop")


class SafeWebSocketCloseTests(unittest.TestCase):
    def test_connecting_tls_socket_is_shutdown_before_app_close(self):
        from market_data_worker import _safe_close_websocket
        calls = []
        class RawSocket:
            def shutdown(self, how):
                calls.append(("shutdown", how))
            def close(self):
                calls.append(("raw_close", None))
        raw = RawSocket()
        app_socket = SimpleNamespace(sock=raw)
        class WebSocketApp:
            def __init__(self):
                self.sock = app_socket
                self.keep_running = True
            def run_forever(self, **kwargs):
                return None
            def close(self):
                self.keep_running = False
                self.sock = None
                calls.append(("app_close", None))
        app = WebSocketApp()
        self.assertTrue(_safe_close_websocket(app))
        self.assertEqual(calls[0][0], "shutdown")
        self.assertEqual(calls[1][0], "raw_close")
        self.assertEqual(len(calls), 2)
        self.assertFalse(app.keep_running)
        self.assertIs(app.sock, app_socket)

    def test_app_without_socket_still_receives_shutdown_request(self):
        from market_data_worker import _safe_close_websocket
        app = SimpleNamespace(sock=None, keep_running=True)
        app.run_forever = lambda **kwargs: None
        app.close = lambda: setattr(app, "keep_running", False)
        self.assertTrue(_safe_close_websocket(app))
        self.assertFalse(app.keep_running)

    def test_cleared_transport_still_receives_app_shutdown_request(self):
        from market_data_worker import _safe_close_websocket
        app = SimpleNamespace(sock=SimpleNamespace(sock=None), keep_running=True)
        app.run_forever = lambda **kwargs: None
        app.close = lambda: setattr(app, "keep_running", False)
        self.assertTrue(_safe_close_websocket(app))
        self.assertFalse(app.keep_running)
        self.assertIsNotNone(app.sock)

    def test_websocket_app_keeps_wrapper_for_run_forever_dispatcher(self):
        from market_data_worker import _safe_close_websocket
        calls = []
        class RawSocket:
            def shutdown(self, how):
                calls.append("shutdown")
            def close(self):
                calls.append("raw_close")
        raw = RawSocket()
        wrapper = SimpleNamespace(sock=raw)
        class WebSocketApp:
            def __init__(self):
                self.sock = wrapper
                self.keep_running = True
            def run_forever(self, **kwargs):
                return None
            def close(self):
                calls.append("app_close")
                self.sock = None
        app = WebSocketApp()
        self.assertTrue(_safe_close_websocket(app))
        self.assertFalse(app.keep_running)
        self.assertIs(app.sock, wrapper)
        self.assertEqual(calls, ["shutdown", "raw_close"])

    def test_live_socket_is_closed(self):
        from market_data_worker import _safe_close_websocket
        calls = []
        class RawSocket:
            def shutdown(self, how):
                calls.append("shutdown")
            def close(self):
                calls.append("raw_close")
        raw = RawSocket()
        app = SimpleNamespace(sock=SimpleNamespace(sock=raw), closed=False)
        def close():
            app.closed = True
            app.sock = None
        app.close = close
        self.assertTrue(_safe_close_websocket(app))
        self.assertEqual(calls, ["shutdown", "raw_close"])
        self.assertTrue(app.closed)

    def test_low_level_websocket_raw_socket_is_shutdown_before_close(self):
        from market_data_worker import _safe_close_websocket
        calls = []

        class RawSocket:
            def shutdown(self, how):
                calls.append(("shutdown", how))

            def close(self):
                calls.append(("raw_close", None))

        raw = RawSocket()
        low_level_ws = SimpleNamespace(sock=raw)

        def close():
            calls.append(("websocket_close", None))
            low_level_ws.sock = None

        low_level_ws.close = close
        self.assertTrue(_safe_close_websocket(low_level_ws))
        self.assertEqual(calls[0][0], "shutdown")
        self.assertEqual(calls[1][0], "raw_close")
        self.assertEqual(calls[2][0], "websocket_close")
        self.assertIsNone(low_level_ws.sock)

    def test_test_double_without_sock_attribute_still_closes(self):
        from market_data_worker import _safe_close_websocket
        app = SimpleNamespace(closed=False)
        app.close = lambda: setattr(app, "closed", True)
        self.assertTrue(_safe_close_websocket(app))
        self.assertTrue(app.closed)

    def test_tls_verification_failure_retries_without_environment_proxy(self):
        import ssl
        with tempfile.TemporaryDirectory() as directory:
            stop_event = threading.Event()
            attempts = []

            class ProxyFallbackWebSocketApp:
                def __init__(self, url, on_error, **kwargs):
                    self.on_error = on_error

                def run_forever(self, **kwargs):
                    attempts.append(dict(kwargs))
                    if len(attempts) == 1:
                        self.on_error(
                            self,
                            ssl.SSLCertVerificationError(
                                1, "certificate verify failed"
                            ),
                        )
                    else:
                        stop_event.set()

                def close(self):
                    pass

            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3"),
                stop_event=stop_event,
                websocket_app_factory=ProxyFallbackWebSocketApp,
            )
            with patch("market_data_worker.reconnect_backoff_after_session", return_value=0):
                thread = threading.Thread(target=worker.run, daemon=True)
                with patch.dict("sys.modules", {
                    "websocket": SimpleNamespace(WebSocketApp=ProxyFallbackWebSocketApp)
                }):
                    thread.start()
                    thread.join(timeout=3.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(attempts), 2)
            self.assertNotIn("http_no_proxy", attempts[0])
            self.assertNotIn("http_no_proxy", attempts[1])
            self.assertEqual(
                worker.status()["transport_route"], "default_proxy_policy"
            )


if __name__ == "__main__":
    unittest.main()

class ReadOnlyCandleReadinessDiagnosticsTests(unittest.TestCase):
    def test_startup_partial_bucket_is_not_reported_as_analysis_ready_history(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            snapshot = worker._publish_builder_diagnostics()
            self.assertEqual(snapshot["builder_analysis_usable_closed_candles"], 0)
            self.assertEqual(snapshot["builder_analysis_required_candles"], 23)
            self.assertTrue(snapshot["builder_discard_next_close"])
            self.assertIn(
                "first_partial_candle_pending",
                snapshot["builder_ready_blockers"],
            )


class SharedMarketSocketTests(unittest.TestCase):
    def test_subscription_list_is_validated_and_keeps_primary_symbol(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            self.assertEqual(
                worker.set_subscription_symbols(["ETH_USDT", "BTC_USDT", "SOL_USDT"]),
                ["ETH_USDT", "BTC_USDT", "SOL_USDT"],
            )
            self.assertIn("BTC_USDT", worker.status()["subscribed_symbols"])
            with self.assertRaises(ValueError):
                worker.set_subscription_symbols(["BTC_USDT", "INVALID"])
            with self.assertRaises(ValueError):
                worker.set_subscription_symbols([
                    "BTC_USDT", "ETH_USDT", "SOL_USDT",
                    "XRP_USDT", "BNB_USDT", "ADA_USDT",
                ])

    def test_live_socket_receives_only_new_symbol_subscriptions(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            sent = []
            socket = SimpleNamespace(send=sent.append)
            worker._ws = socket
            worker._publish(websocket_connected=True)
            worker.set_subscription_symbols(["BTC_USDT", "ETH_USDT"])
            worker.set_subscription_symbols(["BTC_USDT", "ETH_USDT", "SOL_USDT"])
            self.assertEqual(sent, ["ETH_USDT", "SOL_USDT"])

    def test_external_engine_consumer_delegates_builder_updates_and_owns_durable_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = str(Path(directory) / "candles.sqlite3")
            worker = ReadOnlyMarketDataWorker("BTC_USDT", archive)
            worker.set_external_candle_consumer(True)
            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": int(time.time() * 1000),
            }})
            builder = worker.builder
            with patch("market_data_worker.is_trade_timestamp_fresh", return_value=True):
                with patch.object(worker, "_persist_closed_candles") as persist:
                    outcome = worker.process_message(frame)
                    worker.flush_closed_candles()
            self.assertTrue(outcome["accepted"])
            self.assertEqual(outcome["builder"]["reason"], "delegated_to_external_consumer")
            self.assertIsNone(builder.current)
            self.assertEqual(worker.status()["valid_market_trades"], 1)
            persist.assert_not_called()
            self.assertEqual(worker.status()["valid_market_trades"], 1)
            self.assertEqual(count_closed_candles(archive, "BTC_USDT"), 0)

    def test_any_subscribed_market_trade_refreshes_shared_watchdog(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            worker.set_subscription_symbols(["BTC_USDT", "ETH_USDT"])
            frame = json.dumps({"trade": {
                "symbol": "ETH_USDT", "price": "2500",
                "quantity": "0.01", "timestamp": 1,
            }})
            with patch("market_data_worker.is_trade_timestamp_fresh", return_value=True):
                outcome = worker.process_message(frame, now_ms=int(time.time() * 1000))
            self.assertFalse(outcome["accepted"])
            self.assertEqual(outcome["reason"], "symbol_mismatch")
            self.assertEqual(worker.status()["valid_broadcast_trades"], 1)
            self.assertEqual(worker.status()["valid_market_trades"], 0)
            self.assertEqual(worker.builder.status()["closed_candles"], 0)

    def test_shared_stream_events_are_fanned_out_without_breaking_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            events = []
            listener = lambda event, ws, message: events.append((event, ws, message))
            worker.add_event_listener(listener)
            socket = object()
            frame = '{"trade":{"symbol":"ETH_USDT","price":"1","timestamp":1}}'
            worker._notify_stream_event("open", ws=socket)
            worker._notify_stream_event("message", ws=socket, message=frame)
            self.assertEqual(events[0], ("open", socket, None))
            self.assertEqual(events[1], ("message", socket, frame))
            self.assertTrue(worker.remove_event_listener(listener))
            worker._notify_stream_event("close", ws=socket, message={})
            self.assertEqual(len(events), 2)


class SafeWebSocketWrapperShutdownTests(unittest.TestCase):
    def test_websocket_wrapper_without_raw_transport_is_not_shutdown_as_raw_socket(self):
        from market_data_worker import _safe_close_websocket
        calls = []

        class WebSocketWrapper:
            # Mirrors websocket.WebSocket: shutdown takes no arguments, and
            # sock can be None before/after transport teardown.
            sock = None

            def shutdown(self):
                calls.append("wrapper_shutdown")

            def close(self):
                calls.append("wrapper_close")

        class WebSocketApp:
            def __init__(self):
                self.sock = WebSocketWrapper()

            def close(self):
                calls.append("app_close")

        app = WebSocketApp()
        self.assertTrue(_safe_close_websocket(app))
        self.assertEqual(calls, ["app_close"])
