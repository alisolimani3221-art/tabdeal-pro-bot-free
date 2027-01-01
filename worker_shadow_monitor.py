"""Read-only shadow client for the Cloudflare BTC candle Worker.

This module never supplies candles to the trading engine. It polls the Worker,
validates the returned closed OHLCV rows, and stores a compact diagnostic
snapshot for the in-app diagnostics screen.
"""
import json
import math
import os
import threading
import time

import requests

from candle_history import validate_closed_candles

WORKER_BASE_URL = "https://tabdeal-btc-candle-ingest-staging.alisolimani3221.workers.dev"
POLL_INTERVAL_SECONDS = 30
REQUEST_TIMEOUT = (5.0, 10.0)
MAX_CANDLES = 100


def _safe_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _snapshot_row_diagnostics(rows, server_now_ms):
    """Explain exactly why raw Worker rows do or do not qualify as closed minutes."""
    interval_ms = 60_000
    bucket_ms = server_now_ms - (server_now_ms % interval_ms)
    result = {
        "raw_first_open_time_ms": None,
        "raw_last_open_time_ms": None,
        "server_current_bucket_ms": bucket_ms,
        "raw_invalid_timestamp_or_alignment": 0,
        "raw_current_or_future_rows": 0,
        "raw_invalid_ohlcv_rows": 0,
        "raw_ordering_violations": 0,
        "raw_closed_candidate_rows": 0,
        "raw_closed_contiguous_suffix": 0,
        "raw_rejected_samples": [],
    }
    stamps = []
    previous = None
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            result["raw_invalid_timestamp_or_alignment"] += 1
            if len(result["raw_rejected_samples"]) < 5:
                result["raw_rejected_samples"].append({"index": index, "reason": "row_not_object"})
            continue
        stamp = row.get("open_time_ms")
        if _safe_int(stamp) is None or stamp <= 0 or stamp % interval_ms:
            result["raw_invalid_timestamp_or_alignment"] += 1
            reason = "invalid_timestamp_or_alignment"
        elif previous is not None and stamp <= previous:
            result["raw_ordering_violations"] += 1
            reason = "duplicate_or_out_of_order_timestamp"
        else:
            previous = stamp
            if result["raw_first_open_time_ms"] is None:
                result["raw_first_open_time_ms"] = stamp
            result["raw_last_open_time_ms"] = stamp
            if stamp >= bucket_ms:
                result["raw_current_or_future_rows"] += 1
                reason = "current_or_future_bucket"
            else:
                values = []
                valid = True
                for key in ("open", "high", "low", "close", "volume"):
                    value = row.get(key)
                    if isinstance(value, bool):
                        valid = False
                        break
                    try:
                        number = float(value)
                    except (TypeError, ValueError, OverflowError):
                        valid = False
                        break
                    if not math.isfinite(number):
                        valid = False
                        break
                    values.append(number)
                if (not valid or min(values[:4]) <= 0 or values[4] < 0
                        or values[1] < max(values[0], values[3], values[2])
                        or values[2] > min(values[0], values[3], values[1])):
                    result["raw_invalid_ohlcv_rows"] += 1
                    reason = "invalid_ohlcv"
                else:
                    result["raw_closed_candidate_rows"] += 1
                    stamps.append(stamp)
                    reason = None
        if reason and len(result["raw_rejected_samples"]) < 5:
            result["raw_rejected_samples"].append({
                "index": index,
                "open_time_ms": stamp if isinstance(stamp, int) and not isinstance(stamp, bool) else None,
                "delta_from_server_bucket_ms": (
                    stamp - bucket_ms if isinstance(stamp, int) and not isinstance(stamp, bool) else None
                ),
                "reason": reason,
            })
    suffix = 0
    for index in range(len(stamps) - 1, -1, -1):
        if index < len(stamps) - 1 and stamps[index + 1] - stamps[index] != interval_ms:
            break
        suffix += 1
    result["raw_closed_contiguous_suffix"] = suffix
    return result


class WorkerShadowMonitor:
    def __init__(self, state_path, symbol="BTC_USDT", base_url=WORKER_BASE_URL,
                 local_candles_provider=None):
        self.state_path = state_path
        self.symbol = str(symbol).upper()
        self.base_url = str(base_url).rstrip("/")
        self.local_candles_provider = local_candles_provider
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._state = {
            "enabled": True,
            "status": "waiting",
            "last_check_ms": None,
            "last_success_ms": None,
            "error": None,
            "ready": False,
            "required_closed_candles": 23,
            "contiguous_closed_candles": 0,
            "upstream_connected": False,
            "ready_sources": [],
            "server_candle_count": 0,
            "raw_first_open_time_ms": None,
            "raw_last_open_time_ms": None,
            "server_current_bucket_ms": None,
            "raw_invalid_timestamp_or_alignment": 0,
            "raw_current_or_future_rows": 0,
            "raw_invalid_ohlcv_rows": 0,
            "raw_ordering_violations": 0,
            "raw_closed_candidate_rows": 0,
            "raw_closed_contiguous_suffix": 0,
            "raw_rejected_samples": [],
            "server_last_closed_open_time_ms": None,
            "validated_candle_count": 0,
            "local_overlap_count": 0,
            "local_match_count": 0,
            "local_mismatch_count": 0,
            "local_mismatch_fields": {},
            "local_mismatch_examples": [],
            "local_comparison_status": "not_configured",
            "conflict_count": None,
            "source_conflict_count": None,
            "rejected": None,
            "local_trading_feed_unchanged": True,
        }
        self._load()

    def _load(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as stream:
                saved = json.load(stream)
            if isinstance(saved, dict) and saved.get("symbol") == self.symbol:
                self._state.update(saved.get("state", {}))
        except (OSError, ValueError, TypeError):
            pass

    def snapshot(self):
        with self._lock:
            result = dict(self._state)
            result["ready_sources"] = list(self._state.get("ready_sources") or [])
            return result

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="worker-shadow-monitor", daemon=True
        )
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _save(self):
        try:
            directory = os.path.dirname(os.path.abspath(self.state_path))
            os.makedirs(directory, exist_ok=True)
            temporary = self.state_path + ".tmp"
            payload = {"schema": 1, "symbol": self.symbol, "state": self.snapshot()}
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, separators=(",", ":"), allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.state_path)
        except (OSError, TypeError, ValueError):
            pass

    def _request_json(self, path):
        response = requests.get(
            self.base_url + path,
            headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "User-Agent": "TabdealFuturesAnalyzer/1.166 (server diagnostics)",
            },
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError("Worker response is not a JSON object")
        return value

    def poll_once(self):
        now_ms = int(time.time() * 1000)
        snapshot = None
        raw_rows = None
        validated = []
        server_now_ms = None
        contiguous = None
        reported_last = None
        row_diagnostics = {}
        try:
            # One atomic server snapshot keeps readiness and candle history aligned.
            # Use the Worker clock: phone clock skew must not discard valid candles.
            snapshot = self._request_json(
                "/v1/markets/{}/snapshot?interval=1m&limit={}".format(
                    self.symbol, MAX_CANDLES
                )
            )
            if snapshot.get("symbol") != self.symbol or snapshot.get("interval") != "1m":
                raise ValueError("Worker snapshot symbol/interval mismatch")
            raw_rows = snapshot.get("candles")
            if not isinstance(raw_rows, list):
                raise ValueError("Worker snapshot candles field is not a list")
            server_now_ms = _safe_int(snapshot.get("server_time_ms"))
            if server_now_ms is None or server_now_ms <= 0:
                raise ValueError("Worker snapshot server time is invalid")
            row_diagnostics = _snapshot_row_diagnostics(raw_rows, server_now_ms)
            normalized_rows = []
            for row in raw_rows:
                if not isinstance(row, dict):
                    raise ValueError("Worker candle row is not an object")
                normalized_rows.append([
                    row.get("open_time_ms"), row.get("open"), row.get("high"),
                    row.get("low"), row.get("close"), row.get("volume")
                ])
            validated = validate_closed_candles(
                normalized_rows, server_now_ms, interval_ms=60_000, limit=MAX_CANDLES
            )
            comparison = {
                "local_overlap_count": 0,
                "local_match_count": 0,
                "local_mismatch_count": 0,
                "local_mismatch_fields": {},
                "local_mismatch_examples": [],
                "local_comparison_status": "not_configured",
            }
            if self.local_candles_provider is not None:
                try:
                    local_rows = self.local_candles_provider()
                    local_by_time = {}
                    for local_row in local_rows or []:
                        if isinstance(local_row, dict):
                            values = [
                                local_row.get("open_time_ms"), local_row.get("open"),
                                local_row.get("high"), local_row.get("low"),
                                local_row.get("close"), local_row.get("volume"),
                            ]
                        else:
                            values = list(local_row)
                        if len(values) == 6 and _safe_int(values[0]) is not None:
                            local_by_time[values[0]] = values[1:]
                    overlaps = matches = mismatches = 0
                    field_names = ("open", "high", "low", "close", "volume")
                    field_mismatches = {name: 0 for name in field_names}
                    mismatch_examples = []
                    for server_row in validated:
                        stamp, *server_values = server_row
                        if stamp not in local_by_time:
                            continue
                        overlaps += 1
                        local_values = local_by_time[stamp]
                        different_fields = {}
                        for name, left, right in zip(field_names, server_values, local_values):
                            try:
                                a, b = float(left), float(right)
                                tolerance = max(1e-8, max(abs(a), abs(b)) * 1e-8)
                                if not (math.isfinite(a) and math.isfinite(b)) or abs(a-b) > tolerance:
                                    field_mismatches[name] += 1
                                    different_fields[name] = {
                                        "server": a if math.isfinite(a) else None,
                                        "local": b if math.isfinite(b) else None,
                                    }
                            except (TypeError, ValueError, OverflowError):
                                field_mismatches[name] += 1
                                different_fields[name] = {"server": str(left)[:40], "local": str(right)[:40]}
                        if different_fields:
                            mismatches += 1
                            if len(mismatch_examples) < 3:
                                mismatch_examples.append({
                                    "open_time_ms": stamp,
                                    "different_fields": different_fields,
                                })
                        else:
                            matches += 1
                    comparison = {
                        "local_overlap_count": overlaps,
                        "local_match_count": matches,
                        "local_mismatch_count": mismatches,
                        "local_mismatch_fields": field_mismatches,
                        "local_mismatch_examples": mismatch_examples,
                        "local_comparison_status": (
                            "no_overlap" if overlaps == 0 else
                            "mismatch" if mismatches else "match"
                        ),
                    }
                except Exception as compare_exc:
                    comparison["local_comparison_status"] = (
                        "error: {}: {}".format(type(compare_exc).__name__, str(compare_exc)[:100])
                    )
            contiguous = _safe_int(snapshot.get("contiguous_closed_candles"))
            reported_last = _safe_int(snapshot.get("last_closed_open_time_ms"))
            required = _safe_int(snapshot.get("required_closed_candles"))
            if contiguous is None or required != 23:
                raise ValueError("Worker snapshot readiness counts are invalid")
            if snapshot.get("ready") is True and contiguous < 23:
                raise ValueError("Worker ready flag contradicts candle count")
            upstream_connected = snapshot.get("upstream_connected")
            if snapshot.get("ready") is True and upstream_connected is not True:
                raise ValueError("Worker ready flag contradicts upstream connection state")
            if len(validated) < required:
                raise ValueError(
                    "Worker snapshot history is insufficient: server reports at least "
                    "{} contiguous closed candles but only {} validate on server time".format(
                        required, len(validated)
                    )
                )
            if reported_last is not None:
                snapshot_delta = validated[-1][0] - reported_last if validated else None
                if snapshot_delta is None or snapshot_delta < 0 or snapshot_delta > 60_000:
                    raise ValueError(
                        "Worker snapshot timestamp disagrees with returned candle history"
                    )
            with self._lock:
                self._state.update({
                    "enabled": True,
                    "status": "ready" if snapshot.get("ready") is True else "connected_not_ready",
                    "last_check_ms": now_ms,
                    "last_success_ms": now_ms,
                    "error": None,
                    "ready": snapshot.get("ready") is True,
                    "required_closed_candles": required,
                    "contiguous_closed_candles": contiguous,
                    "upstream_connected": snapshot.get("upstream_connected") is True,
                    "ready_sources": snapshot.get("ready_sources") if isinstance(snapshot.get("ready_sources"), list) else [],
                    "server_candle_count": len(raw_rows),
                    **row_diagnostics,
                    "server_last_closed_open_time_ms": _safe_int(snapshot.get("last_closed_open_time_ms")),
                    "validated_candle_count": len(validated),
                    "server_reported_contiguous_candles": contiguous,
                    "server_time_ms": server_now_ms,
                    "validated_first_open_time_ms": validated[0][0] if validated else None,
                    "validated_last_open_time_ms": validated[-1][0] if validated else None,
                    **comparison,
                    "conflict_count": _safe_int(snapshot.get("conflict_count")),
                    "source_conflict_count": _safe_int(snapshot.get("source_conflict_count")),
                    "rejected": snapshot.get("rejected") if isinstance(snapshot.get("rejected"), dict) else None,
                    "local_trading_feed_unchanged": True,
                })
            self._save()
            return self.snapshot()
        except Exception as exc:
            with self._lock:
                self._state.update({
                    "enabled": True,
                    "status": "error",
                    "last_check_ms": now_ms,
                    "ready": False,
                    "required_closed_candles": 23,
                    "contiguous_closed_candles": 0,
                    "upstream_connected": bool(snapshot and snapshot.get("upstream_connected") is True),
                    "ready_sources": [],
                    "server_candle_count": len(raw_rows) if isinstance(raw_rows, list) else 0,
                    **row_diagnostics,
                    "server_last_closed_open_time_ms": reported_last,
                    "validated_candle_count": len(validated),
                    "server_reported_contiguous_candles": contiguous,
                    "server_time_ms": server_now_ms,
                    "validated_first_open_time_ms": validated[0][0] if validated else None,
                    "validated_last_open_time_ms": validated[-1][0] if validated else None,
                    "local_overlap_count": 0,
                    "local_match_count": 0,
                    "local_mismatch_count": 0,
                    "local_mismatch_fields": {},
                    "local_mismatch_examples": [],
                    "local_comparison_status": "unavailable",
                    "conflict_count": None,
                    "source_conflict_count": None,
                    "rejected": None,
                    "error": "{}: {}".format(type(exc).__name__, str(exc)[:180]),
                    "local_trading_feed_unchanged": True,
                })
            self._save()
            return self.snapshot()

    def _run(self):
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(POLL_INTERVAL_SECONDS)
