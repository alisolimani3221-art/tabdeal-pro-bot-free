"""Tests for strict TLS configuration shared by REST and WebSocket clients."""
import ssl
import tempfile
import unittest

from android_tls import tabdeal_websocket_ssl_options, resolve_tabdeal_ca_bundle


class AndroidWebSocketTLSTests(unittest.TestCase):
    def test_websocket_uses_explicit_ca_bundle_and_requires_verification(self):
        with tempfile.NamedTemporaryFile() as bundle:
            bundle.write(b"-----BEGIN CERTIFICATE-----\\nunit-test\\n")
            bundle.flush()
            options = tabdeal_websocket_ssl_options(bundle.name, app_dir="/nonexistent")
        self.assertEqual(options["cert_reqs"], ssl.CERT_REQUIRED)
        self.assertTrue(options["check_hostname"])
        self.assertEqual(options["ca_certs"], bundle.name)

    def test_apk_bundled_ca_bundle_is_preferred(self):
        with tempfile.TemporaryDirectory() as app_dir:
            bundled = app_dir + "/tabdeal-ca.pem"
            fallback = app_dir + "/certifi.pem"
            with open(bundled, "wb") as stream:
                stream.write(b"-----BEGIN CERTIFICATE-----\\nbundled\\n")
            with open(fallback, "wb") as stream:
                stream.write(b"-----BEGIN CERTIFICATE-----\\nfallback\\n")
            self.assertEqual(resolve_tabdeal_ca_bundle(fallback, app_dir), bundled)

    def test_empty_ca_bundle_is_rejected(self):
        with tempfile.NamedTemporaryFile() as bundle:
            with self.assertRaises(FileNotFoundError):
                resolve_tabdeal_ca_bundle(bundle.name, app_dir="/nonexistent")

    def test_missing_ca_bundle_fails_closed(self):
        with tempfile.TemporaryDirectory() as app_dir:
            with self.assertRaises(FileNotFoundError):
                tabdeal_websocket_ssl_options("/definitely/missing/tabdeal-ca.pem", app_dir=app_dir)

    def test_empty_ca_bundle_path_fails_closed(self):
        with tempfile.TemporaryDirectory() as app_dir:
            for value in ("", None, 123):
                with self.subTest(value=value):
                    with self.assertRaises(FileNotFoundError):
                        tabdeal_websocket_ssl_options(value, app_dir=app_dir)


if __name__ == "__main__":
    unittest.main()
