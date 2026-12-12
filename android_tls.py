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


def _build_tabdeal_websocket_context(cafile, app_dir=None, android_ca_pems=None,
                                    include_android_system_roots=True):
    """Build a strict TLS 1.2 SSL context using certifi plus Android platform roots.

    The REST adapter already succeeds with TLS 1.2 on api1.tabdeal.org. Keep the
    WebSocket transport on the same protocol version while preserving full CA
    and hostname validation; this avoids negotiating a different TLS path on
    Android's OpenSSL build.
    """
    resolved = resolve_tabdeal_ca_bundle(cafile, app_dir=app_dir)
    context = ssl.create_default_context(cafile=resolved)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    # The Linux CI probe succeeds with certifi alone, while some Android
    # OpenSSL builds fail path construction when platform roots are merged.
    # Keep both trust modes strict and let the caller retry the alternate set.
    if not isinstance(include_android_system_roots, bool):
        raise ValueError("include_android_system_roots must be bool")
    pems = (
        (_android_system_ca_pems() if android_ca_pems is None else list(android_ca_pems))
        if include_android_system_roots else []
    )
    loaded_android_roots = 0
    for pem in pems:
        try:
            context.load_verify_locations(cadata=pem)
            loaded_android_roots += 1
        except (ssl.SSLError, ValueError, TypeError):
            continue

    trust_source = "certifi_plus_android_system" if loaded_android_roots else "certifi_bundle"
    with open(resolved, "rb") as bundle_stream:
        bundle_sha256 = hashlib.sha256(bundle_stream.read()).hexdigest()
    store_stats = context.cert_store_stats()
    return context, {
        "trust_source": trust_source,
        "android_system_ca_count": loaded_android_roots,
        "ca_bundle": resolved,
        "ca_bundle_sha256": bundle_sha256,
        "ca_cert_count": int(store_stats.get("x509", 0)),
        "ca_crl_count": int(store_stats.get("crl", 0)),
        "openssl_version": ssl.OPENSSL_VERSION,
        "tls_minimum_version": "TLSv1.2",
        "tls_maximum_version": "TLSv1.2",
        "certificate_verification": "required",
        "hostname_verification": True,
    }


def tabdeal_websocket_ssl_options_with_diagnostics(
    cafile, app_dir=None, include_android_system_roots=True
):
    """Return strict websocket-client options and non-secret trust diagnostics."""
    context, diagnostics = _build_tabdeal_websocket_context(
        cafile, app_dir=app_dir,
        include_android_system_roots=include_android_system_roots,
    )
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
