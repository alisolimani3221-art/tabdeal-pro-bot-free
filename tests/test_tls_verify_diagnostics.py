"""Regression tests for exact TLS certificate diagnostics in the paper runner."""
from pathlib import Path
import unittest

class TLSVerifyDiagnosticsTests(unittest.TestCase):
    def test_engine_on_error_persists_openssl_verification_reason(self):
        source = Path("main.py").read_text(encoding="utf-8")
        start = source.index("            def on_error(ws, error):")
        end = source.index("            def on_close(ws", start)
        handler = source[start:end]
        self.assertIn('getattr(error, "verify_code", None)', handler)
        self.assertIn('getattr(error, "verify_message", "")', handler)
        self.assertIn("tls_verify_code=", handler)
        self.assertIn("tls_verify_message=", handler)
        self.assertIn('tls_last_failure="certificate_verification"', handler)

    def test_engine_stream_exception_reaches_diagnostic_callback(self):
        source = Path("main.py").read_text(encoding="utf-8")
        start = source.index("            except Exception as stream_exc:")
        end = source.index("            finally:", start)
        handler = source[start:end]
        self.assertIn("on_error(app, stream_exc)", handler)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", handler)

    def test_engine_uses_certifi_first_then_android_roots_after_verification_failure(self):
        source = Path("main.py").read_text(encoding="utf-8")
        self.assertIn('"use_android_system_roots": False', source)
        self.assertIn('market_connection_state["use_android_system_roots"] = True', source)
        self.assertIn("include_android_system_roots=bool(", source)

    def test_version_is_incremented(self):
        source = Path("main.py").read_text(encoding="utf-8")
        self.assertIn('APP_VERSION = "1.116"', source)

if __name__ == "__main__":
    unittest.main()
