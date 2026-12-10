"""TLS compatibility helpers for the Android Tabdeal REST client."""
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
    """Prefer the CA bundle copied into the APK; fall back to certifi only if needed."""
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


def tabdeal_websocket_ssl_options(cafile, app_dir=None):
    """Return websocket-client TLS options using the APK-bundled, verified CA bundle."""
    resolved = resolve_tabdeal_ca_bundle(cafile, app_dir=app_dir)
    return {"cert_reqs": ssl.CERT_REQUIRED, "ca_certs": resolved, "check_hostname": True}
