"""Read-only comparison of two independent Tabdeal BTC futures broadcast sockets.

Only aggregate diagnostics are printed. No prices, sizes, account data, or
credentials are recorded; no order endpoint is called.
"""
import hashlib
import json
import os
import sys
import threading
import time

import websocket

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trade_stream_probe import BROADCAST_URL, parse_trade_message

SYMBOL = "BTC_USDT"


def probe_two_streams(timeout_seconds=1200):
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 30 <= timeout_seconds <= 1200:
        raise ValueError("timeout_seconds must be an integer from 30 to 1200")

    lock = threading.Lock()
    state = {
        name: {"connected": False, "messages": 0, "valid_fresh_trades": 0,
               "sequence_missing": 0, "sequences": {}, "event_fingerprints": {}, "event_fingerprint_sequences": {}, "duplicate_event_fingerprint_messages": 0, "duplicate_event_fingerprint_same_sequence_messages": 0, "duplicate_event_fingerprint_different_sequence_messages": 0, "trade_id_field_names": set(), "duplicate_sequence_messages": 0,
               "sequence_payload_conflicts": 0, "same_minute_sequence_payload_conflicts": 0,
               "same_minute_same_payload_duplicates": 0, "cross_minute_sequence_reuses": 0,
               "cross_minute_payload_conflicts": 0, "sequence_order_regressions": 0,
               "last_sequence": None, "latest_trade_ms": None,
               "trade_field_shapes": {},
               "close_events": 0, "last_close_code": None, "errors": []}
        for name in ("stream_a", "stream_b")
    }
    apps = {}

    def value_type(value):
        if value is None: return "null"
        if isinstance(value, bool): return "boolean"
        if isinstance(value, (int, float)): return "number"
        if isinstance(value, str): return "string"
        if isinstance(value, list): return "array"
        if isinstance(value, dict): return "object"
        return "other"

    def make_callbacks(name):
        def on_open(app):
            with lock:
                state[name]["connected"] = True
            app.send(SYMBOL)

        def on_message(_app, message):
            parsed = parse_trade_message(message, expected_symbol=SYMBOL)
            field_shapes = {}
            try:
                envelope = json.loads(message)
                trade_obj = envelope.get("trade") if isinstance(envelope, dict) else None
                if isinstance(trade_obj, dict):
                    for key, value in trade_obj.items():
                        field_shapes[str(key)[:80]] = value_type(value)
            except (TypeError, ValueError):
                pass
            with lock:
                row = state[name]
                row["messages"] += 1
                for key, kind in field_shapes.items():
                    counts = row.setdefault("trade_field_shapes", {})
                    shape = counts.setdefault(key, {})
                    shape[kind] = shape.get(kind, 0) + 1
                    normalized_key = key.lower().replace("_", "")
                    if normalized_key in {"id", "tradeid", "tradeuuid", "dealid", "matchid", "executionid"} or normalized_key.endswith("tradeid") or normalized_key.endswith("dealid"):
                        row["trade_id_field_names"].add(key)
                if not parsed.get("ok"):
                    reason = parsed.get("reason", "unknown")
                    if len(row["errors"]) < 5:
                        row["errors"].append(reason)
                    return
                row["valid_fresh_trades"] += 1
                row["latest_trade_ms"] = parsed["timestamp_ms"]
                # Candidate event key excludes sequence because sequence collisions were observed.
                raw_fields = trade_obj if isinstance(trade_obj, dict) else {}
                def raw_first(keys, fallback):
                    for key in keys:
                        if raw_fields.get(key) is not None:
                            return str(raw_fields[key])
                    return str(fallback)
                event_parts = (
                    parsed["symbol"],
                    raw_first(("updated", "timestamp", "time", "T", "tradeTime", "ts"), parsed["timestamp_ms"]),
                    raw_first(("price", "p", "tradePrice", "dealPrice"), parsed["price"]),
                    raw_first(("amount", "quantity", "qty", "q", "volume"), parsed["quantity"]),
                    str(raw_fields.get("side_name") or ""),
                )
                event_fingerprint = hashlib.sha256(json.dumps(event_parts, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
                event_counts = row["event_fingerprints"]
                sequence = parsed.get("sequence")
                if event_fingerprint in event_counts:
                    row["duplicate_event_fingerprint_messages"] += 1
                    previous_sequences = row["event_fingerprint_sequences"].setdefault(event_fingerprint, set())
                    if sequence in previous_sequences:
                        row["duplicate_event_fingerprint_same_sequence_messages"] += 1
                    else:
                        row["duplicate_event_fingerprint_different_sequence_messages"] += 1
                    previous_sequences.add(sequence)
                    event_counts[event_fingerprint] += 1
                else:
                    event_counts[event_fingerprint] = 1
                    row["event_fingerprint_sequences"][event_fingerprint] = {sequence}
                if sequence is None:
                    row["sequence_missing"] += 1
                else:
                    signature_text = str(parsed["timestamp_ms"]) + "|" + format(parsed["price"], ".16g") + "|" + format(parsed["quantity"], ".16g")
                    signature = hashlib.sha256(signature_text.encode()).hexdigest()
                    bucket_ms = (parsed["timestamp_ms"] // 60_000) * 60_000
                    seen_buckets = row["sequences"].setdefault(sequence, {})
                    previous = seen_buckets.get(bucket_ms)
                    if previous is not None:
                        row["duplicate_sequence_messages"] += 1
                        if previous != signature:
                            row["sequence_payload_conflicts"] += 1
                            row["same_minute_sequence_payload_conflicts"] += 1
                        else:
                            row["same_minute_same_payload_duplicates"] += 1
                    else:
                        if seen_buckets:
                            row["cross_minute_sequence_reuses"] += 1
                            if any(value != signature for value in seen_buckets.values()):
                                row["sequence_payload_conflicts"] += 1
                                row["cross_minute_payload_conflicts"] += 1
                        seen_buckets[bucket_ms] = signature
                    if row["last_sequence"] is not None and sequence < row["last_sequence"]:
                        row["sequence_order_regressions"] += 1
                    row["last_sequence"] = sequence

        def on_error(_app, error):
            with lock:
                if len(state[name]["errors"]) < 5:
                    state[name]["errors"].append("websocket_error:" + type(error).__name__)

        def on_close(_app, code, _reason):
            with lock:
                state[name]["close_events"] += 1
                state[name]["last_close_code"] = code

        return on_open, on_message, on_error, on_close

    for name in state:
        on_open, on_message, on_error, on_close = make_callbacks(name)
        apps[name] = websocket.WebSocketApp(
            BROADCAST_URL, on_open=on_open, on_message=on_message,
            on_error=on_error, on_close=on_close
        )

    previous_timeout = websocket.getdefaulttimeout()
    websocket.setdefaulttimeout(15)
    threads = [
        threading.Thread(
            target=app.run_forever,
            kwargs={"ping_interval": 20, "ping_timeout": 10, "reconnect": 0},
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
        shared = set(a["sequences"]) & set(b["sequences"])
        overlap = len(shared)
        shared_event_fingerprints = set(a["event_fingerprints"]) & set(b["event_fingerprints"])
        shared_pairs = [
            (sequence, bucket_ms)
            for sequence in shared
            for bucket_ms in set(a["sequences"][sequence]) & set(b["sequences"][sequence])
        ]
        cross_stream_conflicts = sum(
            1 for sequence, bucket_ms in shared_pairs
            if a["sequences"][sequence][bucket_ms] != b["sequences"][sequence][bucket_ms]
        )
        fresh_at_end = {
            name: row["latest_trade_ms"] is not None and
            0 <= int(time.time() * 1000) - row["latest_trade_ms"] <= 30_000
            for name, row in state.items()
        }
        output = {
            "symbol": SYMBOL,
            "probe_schema_version": 4,
            "field_shape_probe_enabled": True,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "streams": {
                name: {
                    "connected": row["connected"],
                    "messages": row["messages"],
                    "valid_fresh_trades": row["valid_fresh_trades"],
                    "sequence_missing": row["sequence_missing"],
                    "distinct_sequence_count": len(row["sequences"]),
                    "distinct_event_fingerprint_count": len(row["event_fingerprints"]),
                    "duplicate_event_fingerprint_messages": row["duplicate_event_fingerprint_messages"],
                    "duplicate_event_fingerprint_same_sequence_messages": row["duplicate_event_fingerprint_same_sequence_messages"],
                    "duplicate_event_fingerprint_different_sequence_messages": row["duplicate_event_fingerprint_different_sequence_messages"],
                    "trade_id_field_names": sorted(row["trade_id_field_names"]),
                    "duplicate_sequence_messages": row["duplicate_sequence_messages"],
                    "sequence_payload_conflicts": row["sequence_payload_conflicts"],
                    "same_minute_sequence_payload_conflicts": row["same_minute_sequence_payload_conflicts"],
                    "same_minute_same_payload_duplicates": row["same_minute_same_payload_duplicates"],
                    "cross_minute_sequence_reuses": row["cross_minute_sequence_reuses"],
                    "cross_minute_payload_conflicts": row["cross_minute_payload_conflicts"],
                    "sequence_order_regressions": row["sequence_order_regressions"],
                    "trade_field_shapes": row["trade_field_shapes"],
                    "latest_trade_age_ms": (
                        max(0, int(time.time() * 1000) - row["latest_trade_ms"])
                        if row["latest_trade_ms"] is not None else None
                    ),
                    "close_events": row["close_events"],
                    "last_close_code": row["last_close_code"],
                    "diagnostic_samples": row["errors"],
                }
                for name, row in state.items()
            },
            "shared_sequence_count": overlap,
            "shared_event_fingerprint_count": len(shared_event_fingerprints),
            "event_fingerprint_overlap_consistent_in_sample": (len(shared_event_fingerprints) > 0 and all(a["event_fingerprints"][fingerprint] == b["event_fingerprints"][fingerprint] for fingerprint in shared_event_fingerprints)),
            "cross_stream_payload_conflicts": cross_stream_conflicts,
            "shared_sequence_payloads_match": cross_stream_conflicts == 0,
            "fresh_at_end": fresh_at_end,
            "both_streams_received_fresh_trades": (
                a["connected"] and b["connected"]
                and a["valid_fresh_trades"] >= 3 and b["valid_fresh_trades"] >= 3
                and fresh_at_end["stream_a"] and fresh_at_end["stream_b"]
            ),
            "sequence_based_overlap_observed": overlap > 0,
            "same_minute_sequence_deduplication_consistent_in_sample": (
                a["valid_fresh_trades"] >= 3 and b["valid_fresh_trades"] >= 3
                and a["sequence_missing"] == 0 and b["sequence_missing"] == 0
                and overlap > 0 and cross_stream_conflicts == 0
                and a["same_minute_sequence_payload_conflicts"] == 0
                and b["same_minute_sequence_payload_conflicts"] == 0
                and fresh_at_end["stream_a"] and fresh_at_end["stream_b"]
            ),
            "global_sequence_identity_consistent_in_sample": (
                a["valid_fresh_trades"] >= 3 and b["valid_fresh_trades"] >= 3
                and a["sequence_missing"] == 0 and b["sequence_missing"] == 0
                and overlap > 0 and cross_stream_conflicts == 0
                and a["sequence_payload_conflicts"] == 0 and b["sequence_payload_conflicts"] == 0
                and a["cross_minute_sequence_reuses"] == 0 and b["cross_minute_sequence_reuses"] == 0
                and fresh_at_end["stream_a"] and fresh_at_end["stream_b"]
            ),
        }
    return output


if __name__ == "__main__":
    print("READ_ONLY_REDUNDANT_STREAM_PROBE=" + json.dumps(
        probe_two_streams(), ensure_ascii=False, sort_keys=True
    ))
