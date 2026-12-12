"""Tests for strict TLS configuration shared by REST and WebSocket clients."""
import base64
import ssl
import tempfile
import unittest
from unittest.mock import patch

from android_tls import (
    _android_system_ca_pems,
    _build_tabdeal_websocket_context,
    tabdeal_websocket_ssl_options,
    resolve_tabdeal_ca_bundle,
)


class AndroidWebSocketTLSTests(unittest.TestCase):
    def _write_bundle(self, path, label=b"test"):
        import certifi
        with open(certifi.where(), "r", encoding="ascii") as source:
            pem = source.read()
        begin = pem.find("-----BEGIN CERTIFICATE-----")
        marker = "-----END CERTIFICATE-----"
        finish = pem.find(marker, begin) + len(marker)
        with open(path, "w", encoding="ascii") as target:
            target.write(pem[begin:finish] + "\n")

    def test_websocket_uses_strict_custom_context(self):
        with tempfile.NamedTemporaryFile() as bundle:
            self._write_bundle(bundle.name)
            options = tabdeal_websocket_ssl_options(bundle.name, app_dir="/nonexistent")
        self.assertIn("context", options)
        self.assertEqual(options["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(options["context"].minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(options["context"].maximum_version, ssl.TLSVersion.TLSv1_2)
        self.assertTrue(options["context"].check_hostname)
        self.assertEqual(options["cert_reqs"], ssl.CERT_REQUIRED)
        self.assertTrue(options["check_hostname"])
        self.assertNotIn("ca_certs", options)

    def test_apk_bundled_ca_bundle_is_preferred(self):
        with tempfile.TemporaryDirectory() as app_dir:
            bundled = app_dir + "/tabdeal-ca.pem"
            fallback = app_dir + "/certifi.pem"
            self._write_bundle(bundled, b"bundled")
            self._write_bundle(fallback, b"fallback")
            self.assertEqual(resolve_tabdeal_ca_bundle(fallback, app_dir), bundled)

    def test_empty_ca_bundle_is_rejected(self):
        with tempfile.NamedTemporaryFile() as bundle:
            with self.assertRaises(FileNotFoundError):
                resolve_tabdeal_ca_bundle(bundle.name, app_dir="/nonexistent")

    def test_missing_ca_bundle_fails_closed(self):
        with tempfile.TemporaryDirectory() as app_dir:
            with self.assertRaises(FileNotFoundError):
                tabdeal_websocket_ssl_options(
                    "/definitely/missing/tabdeal-ca.pem", app_dir=app_dir
                )

    def test_empty_ca_bundle_path_fails_closed(self):
        with tempfile.TemporaryDirectory() as app_dir:
            for value in ("", None, 123):
                with self.subTest(value=value):
                    with self.assertRaises(FileNotFoundError):
                        tabdeal_websocket_ssl_options(value, app_dir=app_dir)

    def test_android_system_ca_export_reads_system_roots_only(self):
        class FakeCertificate:
            def __init__(self, encoded):
                self.encoded = encoded

            def getEncoded(self):
                return self.encoded

        class FakeAliases:
            def __init__(self, values):
                self.values = iter(values)

            def hasMoreElements(self):
                if not hasattr(self, "next_value"):
                    self.next_value = next(self.values, None)
                return self.next_value is not None

            def nextElement(self):
                value = self.next_value
                del self.next_value
                return value

        class FakeKeyStore:
            def load(self, stream, password):
                self.loaded = (stream, password)

            def aliases(self):
                return FakeAliases(["system:trusted-root", "user:custom-root"])

            def getCertificate(self, alias):
                if alias == "system:trusted-root":
                    return FakeCertificate([0, 1, 2, 255])
                return FakeCertificate([9, 9, 9])

        class FakeKeyStoreClass:
            @staticmethod
            def getInstance(store_type):
                if store_type != "AndroidCAStore":
                    raise AssertionError(store_type)
                return FakeKeyStore()

        def fake_autoclass(name):
            if name == "java.security.KeyStore":
                return FakeKeyStoreClass
            raise ImportError(name)

        with patch.dict("sys.modules", {"jnius": type("Jnius", (), {"autoclass": staticmethod(fake_autoclass)})}):
            pems = _android_system_ca_pems()
        self.assertEqual(len(pems), 1)
        self.assertIn("-----BEGIN CERTIFICATE-----", pems[0])
        self.assertIn(base64.b64encode(bytes([0, 1, 2, 255])).decode("ascii"), pems[0])
        self.assertNotIn(base64.b64encode(bytes([9, 9, 9])).decode("ascii"), pems[0])

    def test_context_adds_android_system_roots_without_disabling_verification(self):
        with tempfile.NamedTemporaryFile() as bundle:
            self._write_bundle(bundle.name)
            # A real public root certificate is taken from the host certifi
            # bundle so the SSL parser validates the additional PEM.
            import certifi
            with open(certifi.where(), "r", encoding="ascii") as stream:
                content = stream.read()
            first = content[content.find("-----BEGIN CERTIFICATE-----"):]
            first = first[:first.find("-----END CERTIFICATE-----") + len("-----END CERTIFICATE-----")]
            context, diagnostics = _build_tabdeal_websocket_context(
                bundle.name, app_dir="/nonexistent", android_ca_pems=[first]
            )
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertEqual(diagnostics["trust_source"], "certifi_plus_android_system")
        self.assertEqual(diagnostics["tls_minimum_version"], "TLSv1.2")
        self.assertEqual(diagnostics["tls_maximum_version"], "TLSv1.2")
        self.assertEqual(diagnostics["android_system_ca_count"], 1)
        self.assertGreater(diagnostics["ca_cert_count"], 0)
        self.assertEqual(len(diagnostics["ca_bundle_sha256"]), 64)
        self.assertTrue(diagnostics["openssl_version"].startswith("OpenSSL"))
        self.assertEqual(diagnostics["ca_crl_count"], 0)

    def test_certifi_only_mode_skips_android_store_and_keeps_strict_verification(self):
        with tempfile.NamedTemporaryFile() as bundle:
            self._write_bundle(bundle.name)
            with patch("android_tls._android_system_ca_pems", side_effect=AssertionError("must not load Android roots")):
                context, diagnostics = _build_tabdeal_websocket_context(
                    bundle.name, app_dir="/nonexistent",
                    include_android_system_roots=False,
                )
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertEqual(diagnostics["trust_source"], "certifi_bundle")
        self.assertEqual(diagnostics["android_system_ca_count"], 0)

    def test_invalid_android_certificate_is_ignored_but_certifi_remains_required(self):
        with tempfile.NamedTemporaryFile() as bundle:
            self._write_bundle(bundle.name)
            context, diagnostics = _build_tabdeal_websocket_context(
                bundle.name, app_dir="/nonexistent", android_ca_pems=["not a certificate"]
            )
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertEqual(diagnostics["trust_source"], "certifi_bundle")
        self.assertEqual(diagnostics["android_system_ca_count"], 0)


if __name__ == "__main__":
    unittest.main()
