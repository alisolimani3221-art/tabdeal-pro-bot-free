"""Regression tests for strict TLS diagnostics on the shared market socket."""
from pathlib import Path
import unittest
import re


class TLSVerifyDiagnosticsTests(unittest.TestCase):
    def test_shared_worker_persists_openssl_verification_reason(self):
        source = Path("market_data_worker.py").read_text(encoding="utf-8")
        start = source.index("            def on_error(ws, error):")
        end = source.index("            def on_close(ws", start)
        handler = source[start:end]
        self.assertIn("_is_certificate_verification_error(error)", handler)
        self.assertIn('"tls_last_failure": "certificate_verification"', handler)
        self.assertIn("_certificate_verification_details(error)", handler)
        self.assertIn('"default_proxy_policy" if certificate_failure', handler)
        self.assertNotIn("CERT_NONE", handler)

    def test_paper_engine_consumes_only_server_candle_snapshots(self):
        source = Path("main.py").read_text(encoding="utf-8")
        feed = Path("server_candle_feed.py").read_text(encoding="utf-8")
        start = source.index("    def _server_only_paper_stream_worker(self, symbol, builder, engine):")
        end = source.index("\\n    def _paper_stream_worker", start)
        runner = source[start:end]
        self.assertIn("with worker._lock:", runner)
        self.assertIn("state = dict(worker._health)", runner)
        self.assertIn("state.get(\"ready\") is True", runner)
        self.assertIn("state.get(\"upstream_connected\") is True", runner)
        self.assertIn("validate_closed_candles", feed)
        self.assertNotIn("shared_market_worker", runner)
        self.assertNotIn("websocket.WebSocket", runner)

    def test_app_and_diagnostic_versions_are_aligned(self):
        source = Path("main.py").read_text(encoding="utf-8")
        diagnostics = Path("ai_diagnostics.py").read_text(encoding="utf-8")
        app_version = re.search(r'APP_VERSION = "([0-9.]+)"', source)
        diagnostic_version = re.search(r'APP_VERSION = "([0-9.]+)"', diagnostics)
        self.assertIsNotNone(app_version)
        self.assertIsNotNone(diagnostic_version)
        self.assertEqual(app_version.group(1), diagnostic_version.group(1))


if __name__ == "__main__":
    unittest.main()
