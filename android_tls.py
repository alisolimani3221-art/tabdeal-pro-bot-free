"""Verified TLS helpers for Tabdeal REST and WebSocket transports.

Android's Java trust manager is the platform source of trusted system roots.
We merge those roots into the bundled Mozilla/certifi store for WebSockets;
certificate and hostname verification remain mandatory.
"""
import base64
import hashlib
import os
import ssl

from requests.adapters import HTTPAdapter


class VerifiedTLS12Adapter(HTTPAdapter):
    """Requests adapter pinned to TLS 1.2 with normal CA verification."""

    def __init__(self, cafile=None, **kwargs):
        self.ssl_context = ssl.create_default_context(cafile=cafile)
        self.ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_context.maximum_version = ssl.TLSVersion.TLSv1_2
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs["ssl_context"] = self.ssl_context
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)


def mount_tabdeal_tls_compat(session, cafile=None):
    """Pin only the Tabdeal API host to TLS 1.2; retain certificate validation."""
    session.mount(
        "https://api1.tabdeal.org/",
        VerifiedTLS12Adapter(cafile=cafile),
    )
    return session


def resolve_tabdeal_ca_bundle(cafile=None, app_dir=None):
    """Prefer the CA bundle copied into the APK; fall back to certifi if needed."""
    root = app_dir or os.path.dirname(os.path.abspath(__file__))
    candidates = [os.path.join(root, "tabdeal-ca.pem")]
    if isinstance(cafile, str) and cafile:
        candidates.append(cafile)
    for candidate in candidates:
        try:
            if not os.path.isfile(candidate) or os.path.getsize(candidate) <= 0:
                continue
            with open(candidate, "rb") as bundle:
                sample = bundle.read(4096)
            if b"BEGIN CERTIFICATE" not in sample:
                continue
            return os.path.abspath(candidate)
        except (OSError, TypeError, ValueError):
            continue
    raise FileNotFoundError("No readable PEM CA bundle is available for verified WebSocket TLS")


def _android_system_ca_pems():
    """Export only Android-preinstalled system CA roots through AndroidCAStore.

    AndroidCAStore distinguishes aliases with the "system:" and "user:" prefixes.
    Only system roots are included; user-installed certificates are deliberately
    excluded, matching Android's default app trust policy on modern releases.
    """
    try:
        from jnius import autoclass
        key_store_class = autoclass("java.security.KeyStore")
        key_store = key_store_class.getInstance("AndroidCAStore")
        key_store.load(None, None)
        aliases = key_store.aliases()
        pem_values = []
        while aliases.hasMoreElements():
            alias = str(aliases.nextElement())
            if not alias.startswith("system:"):
                continue
            try:
                certificate = key_store.getCertificate(alias)
                if certificate is None:
                    continue
                encoded = certificate.getEncoded()
                der = bytes((int(value) & 0xff) for value in encoded)
                if not der:
                    continue
                encoded_b64 = base64.b64encode(der).decode("ascii")
                lines = [encoded_b64[i:i + 64] for i in range(0, len(encoded_b64), 64)]
                pem_values.append(
                    "-----BEGIN CERTIFICATE-----\n"
                    + "\n".join(lines)
                    + "\n-----END CERTIFICATE-----\n"
                )
            except Exception:
                continue
        return pem_values
    except Exception:
        return []


def _build_tabdeal_websocket_context(cafile, app_dir=None, android_ca_pems=None):
    """Build strict TLS 1.2 trust from OpenSSL defaults, certifi and Android roots.

    Passing cafile directly to create_default_context skips OpenSSL's configured
    default trust paths. Load platform/OpenSSL defaults first, then add the
    bundled certifi roots and Android system roots. This is additive trust only:
    certificate-chain and hostname verification remain mandatory on every
    WebSocket attempt.
    """
    resolved = resolve_tabdeal_ca_bundle(cafile, app_dir=app_dir)
    context = ssl.create_default_context()
    default_store_stats = context.cert_store_stats()
    context.load_verify_locations(cafile=resolved)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    pems = _android_system_ca_pems() if android_ca_pems is None else list(android_ca_pems)
    loaded_android_roots = 0
    for pem in pems:
        try:
            context.load_verify_locations(cadata=pem)
            loaded_android_roots += 1
        except (ssl.SSLError, ValueError, TypeError):
            continue

    if loaded_android_roots:
        trust_source = "openssl_defaults_plus_certifi_plus_android_system"
    else:
        trust_source = "openssl_defaults_plus_certifi"
    with open(resolved, "rb") as bundle_stream:
        bundle_sha256 = hashlib.sha256(bundle_stream.read()).hexdigest()
    store_stats = context.cert_store_stats()
    return context, {
        "trust_source": trust_source,
        "android_system_ca_count": loaded_android_roots,
        "ca_bundle": resolved,
        "ca_bundle_sha256": bundle_sha256,
        "openssl_default_ca_count": int(default_store_stats.get("x509", 0)),
        "ca_cert_count": int(store_stats.get("x509", 0)),
        "ca_crl_count": int(store_stats.get("crl", 0)),
        "openssl_version": ssl.OPENSSL_VERSION,
        "tls_minimum_version": "TLSv1.2",
        "tls_maximum_version": "TLSv1.2",
        "certificate_verification": "required",
        "hostname_verification": True,
    }


def tabdeal_websocket_ssl_options_with_diagnostics(cafile, app_dir=None):
    """Return strict websocket-client options and non-secret trust diagnostics."""
    context, diagnostics = _build_tabdeal_websocket_context(cafile, app_dir=app_dir)
    return (
        {
            "context": context,
            "cert_reqs": ssl.CERT_REQUIRED,
            "check_hostname": True,
        },
        dict(diagnostics),
    )


def tabdeal_websocket_ssl_options(cafile, app_dir=None):
    """Return a strict custom SSLContext for websocket-client."""
    options, _diagnostics = tabdeal_websocket_ssl_options_with_diagnostics(
        cafile, app_dir=app_dir
    )
    return options


def tabdeal_websocket_tls_diagnostics(cafile, app_dir=None):
    """Return safe, non-secret information about the effective TLS trust setup."""
    _context, diagnostics = _build_tabdeal_websocket_context(cafile, app_dir=app_dir)
    return dict(diagnostics)
