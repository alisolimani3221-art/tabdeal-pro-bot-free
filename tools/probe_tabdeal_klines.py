"""Read-only five-market probe for Tabdeal Futures 1m candle history.

Only public GET requests are made. No API credentials, account endpoints, or
order endpoints are used. A route is accepted only when each requested symbol
returns at least 23 unique, fully closed, contiguous OHLCV bars.
"""
import json
import math
import sys
import time

import requests

BASE = "https://api1.tabdeal.org/r/fapi/v1"
SYMBOLS = ("BTC_USDT", "ETH_USDT", "XRP_USDT", "BNB_USDT", "SOL_USDT")
INTERVAL = "1m"
LIMIT = 30
TIMEOUT = (8, 15)


def _rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("klines", "data", "rows", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return None


def _validate(payload, now_ms):
    rows = _rows(payload)
    if not isinstance(rows, list):
        return False, "unknown_response_shape", 0
    parsed = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            return False, "row_not_ohlcv_array", len(rows)
        try:
            stamp = int(row[0])
            op, high, low, close, volume = (float(row[i]) for i in range(1, 6))
        except (TypeError, ValueError, OverflowError):
            return False, "nonnumeric_ohlcv", len(rows)
        if stamp <= 0 or stamp % 60_000:
            return False, "timestamp_not_minute_aligned", len(rows)
        if not all(math.isfinite(value) for value in (op, high, low, close, volume)):
            return False, "nonfinite_ohlcv", len(rows)
        if min(op, high, low, close) <= 0 or volume < 0:
            return False, "ohlcv_out_of_range", len(rows)
        if high < max(op, close, low) or low > min(op, close, high):
            return False, "inconsistent_ohlc", len(rows)
        parsed.append((stamp, op, high, low, close, volume))
    parsed.sort(key=lambda item: item[0])
    stamps = [item[0] for item in parsed]
    if len(set(stamps)) != len(stamps):
        return False, "duplicate_timestamps", len(rows)
    current_bucket = now_ms - now_ms % 60_000
    closed = [item for item in parsed if item[0] + 60_000 <= current_bucket]
    if len(closed) < 23:
        return False, "fewer_than_23_closed_bars", len(closed)
    if any(closed[i][0] - closed[i - 1][0] != 60_000
           for i in range(1, len(closed))):
        return False, "closed_history_has_gap", len(closed)
    return True, "validated_contiguous_closed_1m", len(closed)


def probe_symbol(session, symbol):
    url = BASE + "/klines"
    params = {"symbol": symbol, "interval": INTERVAL, "limit": LIMIT}
    try:
        response = session.get(
            url, params=params, timeout=TIMEOUT,
            headers={"Accept": "application/json",
                     "User-Agent": "TabdealFiveMarketHistoryProbe/1.0"},
        )
    except requests.RequestException as exc:
        return {"symbol": symbol, "valid": False,
                "detail": "network_" + type(exc).__name__}
    if response.status_code != 200:
        return {"symbol": symbol, "valid": False,
                "http_status": response.status_code, "detail": "http_error"}
    try:
        payload = response.json()
    except ValueError:
        return {"symbol": symbol, "valid": False, "http_status": 200,
                "detail": "invalid_json"}
    valid, detail, closed_count = _validate(payload, int(time.time() * 1000))
    return {"symbol": symbol, "valid": valid, "http_status": 200,
            "detail": detail, "closed_bars": closed_count}


def main():
    print("READ_ONLY_PROBE=1")
    print("ENDPOINT=/r/fapi/v1/klines")
    print("SYMBOL_COUNT={}".format(len(SYMBOLS)))
    with requests.Session() as session:
        results = [probe_symbol(session, symbol) for symbol in SYMBOLS]
    for result in results:
        print(json.dumps(result, sort_keys=True))
    passed = sum(1 for result in results if result["valid"])
    print("VALID_SYMBOLS={}/{}".format(passed, len(SYMBOLS)))
    print("RESULT={}".format(
        "ALL_FIVE_MARKETS_CONFIRMED" if passed == len(SYMBOLS)
        else "HISTORY_ROUTE_NOT_CONFIRMED_FOR_ALL_MARKETS"
    ))
    # Endpoint availability is an observation, not a code-quality gate.
    # Keep CI green while preserving the explicit RESULT and per-symbol HTTP
    # statuses in the job log; application backfill remains disabled on failure.
    return 0


if __name__ == "__main__":
    sys.exit(main())
