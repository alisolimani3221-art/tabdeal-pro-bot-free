"""Read-only public futures-history probe for Tabdeal.

Tests candidate 1m candle and public recent-trade routes using both the
exchange-native BTC_USDT spelling and the compact BTCUSDT spelling seen in
Tabdeal's REST collection. GET only; no credentials, account or order routes.
A 200 response is not accepted unless its payload has a recognizable schema.
"""
import json
import math
import sys
import time

import requests

BASE = "https://api1.tabdeal.org/r/fapi/v1"
SYMBOLS = ("BTC_USDT", "ETH_USDT", "XRP_USDT", "BNB_USDT", "SOL_USDT")
TIMEOUT = (8, 15)
HEADERS = {
    "Accept": "application/json",
    "User-Agent": "TabdealReadOnlyMarketHistoryProbe/1.1",
}


def _rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("klines", "data", "rows", "result", "trades"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return None


def _validate_klines(payload, now_ms):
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


def _trade_timestamp(row):
    if isinstance(row, dict):
        value = next((row.get(key) for key in
                      ("timestamp_ms", "timestamp", "time", "T", "tradeTime")
                      if row.get(key) is not None), None)
    elif isinstance(row, (list, tuple)):
        # Public trade and aggregate-trade arrays place event time at
        # different offsets. Select the last epoch-shaped value in the
        # timestamp portion rather than mistaking a trade ID for time.
        value = None
        for candidate in reversed(row[3:6]):
            try:
                number = int(candidate)
            except (TypeError, ValueError, OverflowError):
                continue
            millis = number * 1000 if number < 10_000_000_000 else number
            if 946_684_800_000 <= millis <= 4_102_444_800_000:
                value = millis
                break
        if value is None:
            return None
        return value
    else:
        value = None
    try:
        stamp = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp <= 0:
        return None
    return stamp * 1000 if stamp < 10_000_000_000 else stamp


def _validate_trades(payload):
    rows = _rows(payload)
    if not isinstance(rows, list) or not rows:
        return False, "unknown_or_empty_trade_response", 0, None, None
    stamps = []
    valid_rows = 0
    for row in rows:
        stamp = _trade_timestamp(row)
        if stamp is None:
            continue
        if isinstance(row, dict):
            price = next((row.get(key) for key in ("price", "p")
                          if row.get(key) is not None), None)
            qty = next((row.get(key) for key in ("quantity", "qty", "q")
                        if row.get(key) is not None), None)
        elif isinstance(row, (list, tuple)) and len(row) >= 3:
            price, qty = row[1], row[2]
        else:
            continue
        try:
            price, qty = float(price), float(qty)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(price) or not math.isfinite(qty) or price <= 0 or qty <= 0:
            continue
        valid_rows += 1
        stamps.append(stamp)
    if not stamps:
        return False, "trade_rows_missing_valid_price_qty_timestamp", len(rows), None, None
    return True, "validated_public_trade_rows", valid_rows, min(stamps), max(stamps)


def probe(session, route, symbol, compact):
    query_symbol = symbol.replace("_", "") if compact else symbol
    params = {"symbol": query_symbol}
    if route == "klines":
        params.update({"interval": "1m", "limit": 30})
    else:
        params["limit"] = 100
    try:
        response = session.get(
            BASE + "/" + route, params=params, timeout=TIMEOUT, headers=HEADERS
        )
    except requests.RequestException as exc:
        return {"route": route, "symbol": symbol, "query_symbol": query_symbol,
                "valid": False, "detail": "network_" + type(exc).__name__}
    result = {
        "route": route, "symbol": symbol, "query_symbol": query_symbol,
        "http_status": response.status_code, "valid": False,
    }
    if response.status_code != 200:
        result["detail"] = "http_error"
        return result
    try:
        payload = response.json()
    except ValueError:
        result["detail"] = "invalid_json"
        return result
    if route == "klines":
        valid, detail, count = _validate_klines(payload, int(time.time() * 1000))
        result.update({"valid": valid, "detail": detail, "closed_bars": count})
    else:
        valid, detail, count, first, last = _validate_trades(payload)
        result.update({
            "valid": valid, "detail": detail, "valid_trade_rows": count,
            "first_trade_timestamp_ms": first, "last_trade_timestamp_ms": last,
        })
    return result


def main():
    print("READ_ONLY_PROBE=1")
    print("BASE=" + BASE)
    print("ROUTES=klines,trades,aggTrades")
    print("SYMBOL_FORMATS=exchange_native,compact")
    results = []
    with requests.Session() as session:
        for route in ("klines", "trades", "aggTrades"):
            for symbol in SYMBOLS:
                for compact in (False, True):
                    results.append(probe(session, route, symbol, compact))
    for result in results:
        print(json.dumps(result, sort_keys=True))
    for route in ("klines", "trades", "aggTrades"):
        valid = sum(1 for item in results if item["route"] == route and item["valid"])
        print("VALID_{}_CASES={}/{}".format(route.upper(), valid, len(SYMBOLS) * 2))
    print("RESULT=DIAGNOSTIC_ONLY_BACKFILL_REMAINS_DISABLED_UNLESS_SCHEMA_AND_COVERAGE_ARE_VALIDATED")
    # Discovery is diagnostic, not a CI quality gate. Never enable backfill
    # merely because a speculative route returned HTTP 200.
    return 0


if __name__ == "__main__":
    sys.exit(main())
