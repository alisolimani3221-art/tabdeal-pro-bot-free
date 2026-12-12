"""Regression guard for v1.106 per-socket TLS and timeout configuration."""
import ast
from pathlib import Path
import unittest


class WebSocketTimeoutConfigTests(unittest.TestCase):
    def test_live_runner_does_not_set_process_wide_socket_timeout(self):
        source = Path("main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "setdefaulttimeout"
        ]
        self.assertEqual(
            calls, [],
            "the paper runner must not impose a process-wide socket timeout",
        )


    def test_paper_runner_uses_shared_worker_without_second_socket(self):
        main_source = Path("main.py").read_text(encoding="utf-8")
        worker_source = Path("market_data_worker.py").read_text(encoding="utf-8")
        tree = ast.parse(main_source)
        direct_connects = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "app"
        ]
        self.assertEqual(direct_connects, [])
        self.assertNotIn("websocket.WebSocket(", main_source)
        self.assertIn("shared_market_worker.add_event_listener", main_source)
        self.assertIn("shared_market_worker.set_subscription_symbols", main_source)
        self.assertIn("shared_event_queue", main_source)
        self.assertIn("app.run_forever(**run_options)", worker_source)
        self.assertIn('"sslopt": ssl_options', worker_source)
        self.assertIn('"ping_interval": 20', worker_source)
        self.assertIn('"ping_timeout": 10', worker_source)
        self.assertIn("tabdeal_websocket_ssl_options_with_diagnostics", worker_source)

    def test_market_data_worker_uses_trade_watchdog_and_owns_ping_pong(self):
        main_source = Path("main.py").read_text(encoding="utf-8")
        worker_source = Path("market_data_worker.py").read_text(encoding="utf-8")
        self.assertNotIn("monitor_stream_silence", main_source)
        self.assertNotIn("TradeStreamWatchdog", main_source)
        self.assertIn("TradeStreamWatchdog", worker_source)
        self.assertIn("trade_silence_timeout=45.0", worker_source)
        self.assertIn("self.trade_watchdog.connected()", worker_source)
        self.assertIn("self.trade_watchdog.mark_valid_trade()", worker_source)
        self.assertIn("self.trade_watchdog.is_stale()", worker_source)
        self.assertIn('"websocket_trade_silence_timeout"', worker_source)
        self.assertIn('"ping_interval": 20', worker_source)
        self.assertIn('"ping_timeout": 10', worker_source)

    def test_tls_verification_failure_preserves_default_proxy_route(self):
        source = Path("market_data_worker.py").read_text(encoding="utf-8")
        start = source.index("            def on_error(ws, error):")
        end = source.index("            def on_ping(ws, message):", start)
        handler = source[start:end]
        self.assertIn("_is_certificate_verification_error(error)", handler)
        self.assertIn('"default_proxy_policy" if certificate_failure', handler)
        self.assertIn('"direct_no_proxy_retry"', handler)
        self.assertIn('"tls_last_failure": "certificate_verification"', handler)
        self.assertNotIn("CERT_NONE", handler)
        self.assertIn('if self.status().get("transport_route") == "direct_no_proxy_retry":', source)

if __name__ == "__main__":
    unittest.main()
