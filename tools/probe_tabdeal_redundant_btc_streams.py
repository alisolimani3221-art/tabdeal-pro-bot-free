"""Read-only comparison of two independent Tabdeal BTC futures broadcast sockets.

Only aggregate diagnostics are printed. No prices, sizes, account data, or
credentials are recorded; no order endpoint is called.
"""
import json
import threading
import time

import certifi
import websocket

from android_tls import tabdeal_websocket_ssl_options
from trade_stream_probe import BROADCAST_URL, is_trade_timestamp_fresh, parse_trade_message

SYMBOL = "BTC_USDT"


def probe_two_streams(timeout_seconds=120):
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 30 <= timeout_seconds <= 300:
        raise ValueError("timeout_seconds must be an integer from 30 to 300")

    lock = threading.Lock()
    state = {
        name: {"connected": False, "messages": 0, "valid_fresh_trades": 0,
               "sequence_missing": 0, "sequences": set(), "latest_trade_ms": None,
               "errors": []}
        for name in ("stream_a", "stream_b")
    }
    apps = {}

    def make_callbacks(name):
        def on_open(app):
            with lock:
                state[name]["connected"] = True
            app.send(SYMBOL)

        def on_message(_app, message):
            parsed = parse_trade_message(message, expected_symbol=SYMBOL)
            with lock:
                row = state[name]
                row["messages"] += 1
                if not parsed.get("ok"):
                    reason = parsed.get("reason", "unknown")
                    if len(row["errors"]) < 5:
                        row["errors"].append(reason)
                    return
                if not is_trade_timestamp_fresh(parsed.get("timestamp_ms")):
                    if len(row["errors"]) < 5:
                        row["errors"].append("stale_trade_timestamp")
                    return
                row["valid_fresh_trades"] += 1
                row["latest_trade_ms"] = parsed["timestamp_ms"]
                sequence = parsed.get("sequence")
                if sequence is None:
                    row["sequence_missing"] += 1
                else:
                    row["sequences"].add(sequence)

        def on_error(_app, error):
            with lock:
                if len(state[name]["errors"]) < 5:
                    state[name]["errors"].append("websocket_error:" + type(error).__name__)

        return on_open, on_message, on_error

    for name in state:
        on_open, on_message, on_error = make_callbacks(name)
        apps[name] = websocket.WebSocketApp(
            BROADCAST_URL, on_open=on_open, on_message=on_message, on_error=on_error
        )

    previous_timeout = websocket.getdefaulttimeout()
    websocket.setdefaulttimeout(15)
    threads = [
        threading.Thread(
            target=app.run_forever,
            kwargs={"ping_interval": 20, "ping_timeout": 10, "reconnect": 0,
                    "sslopt": tabdeal_websocket_ssl_options(certifi.where())},
            daemon=True,
        )
        for app in apps.values()
    ]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    try:
        time.sleep(timeout_seconds)
    finally:
        for app in apps.values():
            try:
                app.close()
            except Exception:
                pass
        for thread in threads:
            thread.join(timeout=10)
        websocket.setdefaulttimeout(previous_timeout)

    with lock:
        a, b = state["stream_a"], state["stream_b"]
        overlap = len(a["sequences"] & b["sequences"])
        output = {
            "symbol": SYMBOL,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "streams": {
                name: {
                    "connected": row["connected"],
                    "messages": row["messages"],
                    "valid_fresh_trades": row["valid_fresh_trades"],
                    "sequence_missing": row["sequence_missing"],
                    "distinct_sequence_count": len(row["sequences"]),
                    "latest_trade_age_ms": (
                        max(0, int(time.time() * 1000) - row["latest_trade_ms"])
                        if row["latest_trade_ms"] is not None else None
                    ),
                    "diagnostic_samples": row["errors"],
                }
                for name, row in state.items()
            },
            "shared_sequence_count": overlap,
            "both_streams_received_fresh_trades": (
                a["connected"] and b["connected"]
                and a["valid_fresh_trades"] >= 3 and b["valid_fresh_trades"] >= 3
            ),
            "sequence_based_overlap_observed": overlap > 0,
            "safe_to_design_sequence_deduplication": (
                a["valid_fresh_trades"] >= 3 and b["valid_fresh_trades"] >= 3
                and a["sequence_missing"] == 0 and b["sequence_missing"] == 0
                and overlap > 0
            ),
        }
    return output


if __name__ == "__main__":
    print("READ_ONLY_REDUNDANT_STREAM_PROBE=" + json.dumps(
        probe_two_streams(), ensure_ascii=False, sort_keys=True
    ))
