"""Read-only recovery probe for the authoritative Cloudflare candle snapshot.

The app's only supported candle source is the server snapshot consumed by
ServerCandleFeed. Do not guess exchange REST paths: Tabdeal's published Futures
API documents market metadata and depth, but does not publish a public kline
history route. This probe uses an isolated builder and one GET to the same
Cloudflare snapshot endpoint as the live feed. It never mutates the live
builder, archives candles locally, or submits orders.
"""
import requests


def probe(timeout=3):
    """Validate the configured Cloudflare snapshot without touching live state."""
    if isinstance(timeout, bool):
        raise ValueError("timeout must be between 0 and 10 seconds")
    try:
        timeout = float(timeout)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("timeout must be between 0 and 10 seconds")
    if not 0 < timeout <= 10:
        raise ValueError("timeout must be between 0 and 10 seconds")

    from market_candles import TradeCandleBuilder
    from server_candle_feed import REQUIRED_CANDLES, ServerCandleFeed

    http = {"status": None}

    def request_get(url, headers=None, timeout=None):
        requested = timeout if isinstance(timeout, (tuple, list)) else (timeout, timeout)
        connect_timeout = min(5.0, float(requested[0] or 3.0))
        read_timeout = min(10.0, float(requested[1] or 3.0))
        response = requests.get(
            url,
            headers=headers,
            timeout=(connect_timeout, read_timeout),
        )
        http["status"] = response.status_code
        return response

    builder = TradeCandleBuilder("BTC_USDT", max_candles=2000)
    feed = ServerCandleFeed(
        symbol="BTC_USDT",
        builder=builder,
        request_get=request_get,
        poll_interval=3.0,
    )
    health = feed.poll_once()
    builder_status = health.get("builder_status") or builder.status()
    count = int(health.get("closed_candles") or 0)
    valid = (
        health.get("ready") is True
        and health.get("upstream_connected") is True
        and builder_status.get("ready") is True
        and count >= REQUIRED_CANDLES
    )
    detail = (
        "validated {} contiguous closed 1m candles from Cloudflare snapshot".format(count)
        if valid else
        str(health.get("last_error") or "Cloudflare snapshot did not pass readiness validation")
    )
    return {
        "status": "validated_server_snapshot" if valid else "server_snapshot_not_ready",
        "source": "cloudflare_worker_https",
        "live_orders": False,
        "local_fallback": False,
        "phone_websocket": False,
        "results": [{
            "root": "cloudflare_worker",
            "path": "/v1/markets/BTC_USDT/snapshot?interval=1m&limit=500",
            "symbol": "BTC_USDT",
            "http_status": http["status"],
            "valid": valid,
            "detail": detail[:240],
            "rows": count,
            "kind": "candle",
        }],
    }


if __name__ == "__main__":
    import json
    print(json.dumps(probe(), sort_keys=True))
