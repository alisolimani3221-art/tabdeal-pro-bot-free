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

    def test_paper_runner_uses_per_socket_handshake_and_read_timeouts(self):
        source = Path("main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "app"
        ]
        self.assertTrue(calls, "paper runner must connect its owned WebSocket")
        self.assertTrue(any(
            kw.arg is None and isinstance(kw.value, ast.Name)
            and kw.value.id == "connect_options"
            for kw in calls[0].keywords
        ), "connection options must be passed as a single audited mapping")
        option_assignments = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name)
                    and target.id == "connect_options"
                    for target in node.targets)
            and isinstance(node.value, ast.Dict)
        ]
        self.assertTrue(option_assignments)
        options = {
            key.value: value for key, value in zip(
                option_assignments[0].value.keys,
                option_assignments[0].value.values
            ) if isinstance(key, ast.Constant)
        }
        self.assertEqual(ast.literal_eval(options["timeout"]), 12.0)
        self.assertIn("sslopt", options)
        self.assertIn("http_no_proxy", source)

        settimeout_calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "settimeout"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "app"
        ]
        self.assertTrue(settimeout_calls, "established socket needs bounded polling")
        self.assertEqual(ast.unparse(settimeout_calls[0].args[0]), "socket_poll_seconds")
        assignments = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name)
                    and target.id == "socket_poll_seconds"
                    for target in node.targets)
        ]
        self.assertTrue(assignments)
        self.assertEqual(ast.literal_eval(assignments[0].value), 1.0)

        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "recv_data"
            for node in ast.walk(tree)
        ))
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "ping"
            for node in ast.walk(tree)
        ))
        self.assertIn("WebSocket pong timeout", source)

    def test_market_data_worker_uses_trade_watchdog_without_global_timeout(self):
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
        self.assertIn("ping_interval_seconds = 20.0", main_source)
        self.assertIn("pong_timeout_seconds = 10.0", main_source)
        self.assertIn('"ping_interval": 20', worker_source)
        self.assertIn('"ping_timeout": 10', worker_source)

    def test_low_level_connect_exception_arms_direct_proxy_fallback(self):
        source = Path("main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        handlers = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.ExceptHandler)
            and isinstance(node.type, ast.Name)
            and node.type.id == "Exception"
            and any(
                isinstance(child, ast.Name) and child.id == "stream_exc"
                for child in ast.walk(node)
            )
        ]
        self.assertTrue(handlers, "low-level WebSocket.connect() exception handler is required")
        handler_source = ast.get_source_segment(source, handlers[0])
        self.assertIn("SSLCertVerificationError", handler_source)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", handler_source)
        self.assertIn('market_connection_state["bypass_proxy"] = True', handler_source)
        self.assertLess(
            handler_source.index('market_connection_state["bypass_proxy"] = True'),
            handler_source.index("on_error(app, stream_exc)"),
            "fallback must be armed before the callback and before next retry",
        )


if __name__ == "__main__":
    unittest.main()
