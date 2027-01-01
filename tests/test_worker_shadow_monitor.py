import json
import os
import tempfile
import unittest
from unittest.mock import patch

from worker_shadow_monitor import WorkerShadowMonitor


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def server_snapshot(server_now_ms, count=23, ready=True, upstream=True):
    closed_minute = (server_now_ms // 60_000 - 1) * 60_000
    rows = []
    for index in range(count):
        stamp = closed_minute - (count - index - 1) * 60_000
        rows.append({
            "open_time_ms": stamp, "open": 100.0, "high": 102.0,
            "low": 99.0, "close": 101.0, "volume": 5.0,
        })
    return {
        "symbol": "BTC_USDT",
        "interval": "1m",
        "candles": rows,
        "server_time_ms": server_now_ms,
        "required_closed_candles": 23,
        "contiguous_closed_candles": count,
        "ready": ready,
        "upstream_connected": upstream,
        "last_closed_open_time_ms": closed_minute,
        "forming_candle": None,
        "conflict_count": 0,
        "source_conflict_count": 0,
        "rejected": {"primary": 0, "backup": 0},
    }


class WorkerShadowMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "shadow.json")
        self.monitor = WorkerShadowMonitor(self.path)

    def tearDown(self):
        self.temp.cleanup()

    @patch("worker_shadow_monitor.requests.get")
    @patch("worker_shadow_monitor.time.time")
    def test_uses_one_atomic_snapshot_and_server_clock_not_phone_clock(self, clock, get):
        server_now = 1_800_000_000_000
        clock.return_value = (server_now + 3_600_000) / 1000
        get.return_value = FakeResponse(server_snapshot(server_now))
        state = self.monitor.poll_once()

        self.assertEqual(get.call_count, 1)
        self.assertIn("/snapshot?interval=1m&limit=100", get.call_args.args[0])
        self.assertEqual(state["status"], "ready")
        self.assertTrue(state["ready"])
        self.assertEqual(state["validated_candle_count"], 23)
        self.assertEqual(state["contiguous_closed_candles"], 23)
        self.assertTrue(state["local_trading_feed_unchanged"])
        with open(self.path, "r", encoding="utf-8") as stream:
            saved = json.load(stream)
        self.assertEqual(saved["state"]["status"], "ready")

    @patch("worker_shadow_monitor.requests.get")
    def test_rejects_snapshot_whose_rows_do_not_match_reported_continuity(self, get):
        server_now = 1_800_000_000_000
        payload = server_snapshot(server_now, count=6, ready=False)
        payload["contiguous_closed_candles"] = 23
        get.return_value = FakeResponse(payload)
        state = self.monitor.poll_once()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(state["status"], "error")
        self.assertIn("only 6 validate on server time", state["error"])
        # Keep raw evidence on failure to distinguish a short response from
        # a validation/gap problem.
        self.assertEqual(state["server_candle_count"], 6)
        self.assertEqual(state["validated_candle_count"], 6)
        self.assertEqual(state["server_reported_contiguous_candles"], 23)
        self.assertEqual(state["server_time_ms"], server_now)
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_disconnected_upstream_is_not_reported_ready(self, get):
        server_now = 1_800_000_000_000
        get.return_value = FakeResponse(server_snapshot(server_now, ready=False, upstream=False))
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "connected_not_ready")
        self.assertFalse(state["ready"])
        self.assertFalse(state["upstream_connected"])

    @patch("worker_shadow_monitor.requests.get")
    def test_local_comparison_remains_diagnostic_only(self, get):
        server_now = 1_800_000_000_000
        payload = server_snapshot(server_now)
        stamp = payload["candles"][-1]["open_time_ms"]
        get.return_value = FakeResponse(payload)
        local = [stamp, 100.0, 102.0, 99.0, 100.5, 5.0]
        monitor = WorkerShadowMonitor(
            self.path, local_candles_provider=lambda: [local]
        )
        state = monitor.poll_once()
        self.assertEqual(state["status"], "ready")
        self.assertEqual(state["local_comparison_status"], "mismatch")
        self.assertEqual(state["local_mismatch_fields"]["close"], 1)
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_network_error_clears_stale_ready_state(self, get):
        server_now = 1_800_000_000_000
        get.return_value = FakeResponse(server_snapshot(server_now))
        first = self.monitor.poll_once()
        last_success = first["last_success_ms"]
        get.side_effect = TimeoutError("network timeout")
        second = self.monitor.poll_once()
        self.assertEqual(second["status"], "error")
        self.assertFalse(second["ready"])
        self.assertFalse(second["upstream_connected"])
        self.assertEqual(second["contiguous_closed_candles"], 0)
        self.assertEqual(second["validated_candle_count"], 0)
        self.assertEqual(second["server_candle_count"], 0)
        self.assertEqual(second["ready_sources"], [])
        self.assertIsNone(second["server_last_closed_open_time_ms"])
        self.assertEqual(second["local_comparison_status"], "unavailable")
        self.assertEqual(second["last_success_ms"], last_success)
        self.assertIn("network timeout", second["error"])


    @patch("worker_shadow_monitor.requests.get")
    def test_reports_raw_timestamp_reason_when_server_count_exceeds_closed_rows(self, get):
        server_now = 1_800_000_000_000
        payload = server_snapshot(server_now, count=23, ready=False)
        # Simulate a Worker history whose minute buckets are shifted into the
        # future relative to its own server clock. Only the first row is closed.
        for row in payload["candles"]:
            row["open_time_ms"] += 22 * 60_000
        payload["last_closed_open_time_ms"] = payload["candles"][-1]["open_time_ms"]
        payload["contiguous_closed_candles"] = 23
        get.return_value = FakeResponse(payload)
        state = self.monitor.poll_once()

        self.assertEqual(state["status"], "error")
        self.assertEqual(state["server_candle_count"], 23)
        self.assertEqual(state["validated_candle_count"], 1)
        self.assertEqual(state["raw_closed_candidate_rows"], 1)
        self.assertEqual(state["raw_closed_contiguous_suffix"], 1)
        self.assertEqual(state["raw_current_or_future_rows"], 22)
        self.assertEqual(state["server_current_bucket_ms"], server_now - (server_now % 60_000))
        self.assertEqual(
            state["raw_rejected_samples"][0]["reason"], "current_or_future_bucket"
        )
        self.assertTrue(state["local_trading_feed_unchanged"])


if __name__ == "__main__":
    unittest.main()
