"""Read-only capability probe for Tabdeal Futures history/backfill routes.

No endpoint is assumed to be Binance-compatible. This probe records the exact
HTTP status and validates response shapes before any route can be used by the
app for candle recovery. It never submits orders.
"""
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request

ROOTS = (
    "https://api1.tabdeal.org/r/fapi/v1",
    "https://api1.tabdeal.org/fapi/v1",
)
SYMBOLS = ("BTC_USDT", "BTCUSDT")


def _verified_ssl_context():
    """Use the app's additive, certificate-verified Android/Certifi trust store."""
    import certifi
    from android_tls import tabdeal_websocket_ssl_options_with_diagnostics

    options, _diagnostics = tabdeal_websocket_ssl_options_with_diagnostics(
        certifi.where(), app_dir=os.path.dirname(os.path.abspath(__file__))
    )
    return options["context"]


def _rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "rows", "trades", "klines", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return None


def _valid_klines(payload):
    rows = _rows(payload)
    if not isinstance(rows, list) or len(rows) < 23:
        return False, "response has fewer than 23 candle rows", 0
    parsed = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            return False, "candle row has fewer than six OHLCV fields", len(rows)
        try:
            stamp = int(row[0])
            values = [float(row[index]) for index in range(1, 6)]
        except (TypeError, ValueError, OverflowError):
            return False, "candle fields are not numeric", len(rows)
        if stamp <= 0 or stamp % 60000:
            return False, "candle timestamp is not epoch-minute aligned", len(rows)
        if not all(math.isfinite(value) for value in values):
            return False, "candle OHLCV contains non-finite values", len(rows)
        op, high, low, close, volume = values
        if min(op, high, low, close) <= 0 or volume < 0:
            return False, "candle prices/volume outside valid range", len(rows)
        if high < max(op, close, low) or low > min(op, close, high):
            return False, "inconsistent OHLC range", len(rows)
        parsed.append((stamp, op, high, low, close, volume))
    parsed.sort(key=lambda item: item[0])
    if len({row[0] for row in parsed}) != len(parsed):
        return False, "duplicate candle timestamps", len(rows)
    if any(parsed[index][0] - parsed[index - 1][0] != 60000
           for index in range(1, len(parsed))):
        return False, "candle history contains a gap", len(rows)
    now_bucket = int(time.time() * 1000) // 60000 * 60000
    closed = [row for row in parsed if row[0] < now_bucket]
    if len(closed) < 23:
        return False, "fewer than 23 fully closed candles", len(rows)
    return True, "validated {} contiguous closed 1m candles".format(len(closed)), len(rows)


def _valid_trade_rows(payload):
    rows = _rows(payload)
    if not isinstance(rows, list) or not rows:
        return False, "response has no trade rows", 0
    valid = 0
    for row in rows:
        if isinstance(row, dict):
            price = row.get("price", row.get("p"))
            qty = row.get("qty", row.get("quantity", row.get("q")))
            stamp = row.get("time", row.get("timestamp", row.get("T")))
        elif isinstance(row, (list, tuple)) and len(row) >= 5:
            price, qty, stamp = row[1], row[2], row[4]
        else:
            continue
        try:
            p, q, t = float(price), float(qty), int(stamp)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(p) and math.isfinite(q) and p > 0 and q > 0 and t > 0:
            valid += 1
    return valid > 0, "validated {} trade rows".format(valid), len(rows)


def _request(url, timeout, ssl_context):
    request = urllib.request.Request(
        url, headers={"User-Agent": "FuturesAnalyzer-HistoryProbe/1.0",
                      "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=ssl_context) as response:
            body = response.read(2_000_000).decode("utf-8")
            return response.status, json.loads(body), ""
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(400).decode("utf-8", "replace").replace("\\n", " ")
        except Exception:
            detail = ""
        return exc.code, None, detail[:160]
    except Exception as exc:
        return None, None, "{}: {}".format(type(exc).__name__, str(exc)[:160])


def probe(timeout=3):
    if isinstance(timeout, bool):
        raise ValueError("timeout must be between 0 and 5 seconds")
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 5:
        raise ValueError("timeout must be between 0 and 5 seconds")
    reports = []
    try:
        ssl_context = _verified_ssl_context()
    except Exception as exc:
        detail = "verified TLS context unavailable: {}: {}".format(
            type(exc).__name__, str(exc)[:160]
        )
        return {
            "status": "verified_tls_context_unavailable",
            "live_orders": False,
            "results": [{
                "root": root, "path": path, "symbol": symbol,
                "http_status": None, "valid": False, "detail": detail,
                "rows": 0, "kind": kind,
            } for root in ROOTS for symbol in SYMBOLS for path, _params, kind in (
                ("klines", {}, "candle"), ("trades", {}, "trades"),
                ("aggTrades", {}, "trades"), ("historicalTrades", {}, "trades"),
                ("continuousKlines", {}, "candle"),
            )],
        }
    now_ms = int(time.time() * 1000)
    # Try both documented read-only routing prefixes and the direct futures
    # prefix. Both exchange-native symbol spellings are checked.
    for root in ROOTS:
        for symbol in SYMBOLS:
            cases = (
                ("klines", {"symbol": symbol, "interval": "1m", "limit": "30"}, "candle"),
                ("trades", {"symbol": symbol, "limit": "1000"}, "trades"),
                ("aggTrades", {
                    "symbol": symbol, "startTime": str(now_ms - 30 * 60_000),
                    "endTime": str(now_ms), "limit": "1000",
                }, "trades"),
                ("historicalTrades", {"symbol": symbol, "limit": "1000"}, "trades"),
                ("continuousKlines", {
                    "pair": symbol, "contractType": "PERPETUAL",
                    "interval": "1m", "limit": "30",
                }, "candle"),
            )
            for path, params, kind in cases:
                url = root + "/" + path + "?" + urllib.parse.urlencode(params)
                status, payload, error = _request(url, timeout, ssl_context)
                if payload is None:
                    reports.append({
                        "root": root, "path": path, "symbol": symbol,
                        "http_status": status, "valid": False,
                        "detail": error or "no JSON payload", "rows": 0,
                        "kind": kind,
                    })
                    continue
                valid, detail, count = (
                    _valid_klines(payload) if kind == "candle"
                    else _valid_trade_rows(payload)
                )
                reports.append({
                    "root": root, "path": path, "symbol": symbol,
                    "http_status": status, "valid": valid,
                    "detail": detail, "rows": count, "kind": kind,
                })
    valid_candles = any(x["valid"] and x["kind"] == "candle" for x in reports)
    valid_trades = any(x["valid"] and x["kind"] == "trades" for x in reports)
    return {
        "status": (
            "validated_public_klines" if valid_candles else
            "validated_public_trade_history" if valid_trades else
            "no_validated_public_history_endpoint"
        ),
        "live_orders": False,
        "results": reports,
    }


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
