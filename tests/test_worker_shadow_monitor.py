import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from worker_shadow_monitor import WorkerShadowMonitor

# Regression: readiness totals may exceed the endpoint's capped response window.


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _server_candle_payload(start_open_time_ms, count=23):
    rows = []
    for index in range(count):
        stamp = start_open_time_ms + index * 60_000
        rows.append({
            "open_time_ms": stamp, "open": 100.0, "high": 102.0,
            "low": 99.0, "close": 101.0, "volume": 5.0,
        })
    return {
        "symbol": "BTC_USDT", "interval": "1m", "candles": rows,
    }


class WorkerShadowMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "shadow.json")
        self.monitor = WorkerShadowMonitor(self.path)

    def tearDown(self):
        self.temp.cleanup()

    @patch("worker_shadow_monitor.requests.get")
    def test_polls_readiness_and_candles_without_touching_local_feed(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "ready_sources": ["primary", "backup"],
            "last_closed_open_time_ms": closed_minute,
            "conflict_count": 0, "source_conflict_count": 0,
            "rejected": {"primary": 0, "backup": 0},
        }
        candles = _server_candle_payload(closed_minute - 22 * 60_000)
        get.side_effect = [FakeResponse(readiness), FakeResponse(candles)]
        state = self.monitor.poll_once()
        self.assertEqual(get.call_count, 2)
        self.assertEqual(state["status"], "ready")
        self.assertTrue(state["ready"])
        self.assertEqual(state["validated_candle_count"], 23)
        self.assertTrue(state["local_trading_feed_unchanged"])
        with open(self.path, "r", encoding="utf-8") as stream:
            saved = json.load(stream)
        self.assertEqual(saved["state"]["status"], "ready")

    @patch("worker_shadow_monitor.requests.get")
    def test_accepts_one_minute_rollover_between_readiness_and_candles(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "last_closed_open_time_ms": closed_minute - 60_000,
        }
        candles = _server_candle_payload(closed_minute - 22 * 60_000)
        get.side_effect = [FakeResponse(readiness), FakeResponse(candles)]
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "ready")
        self.assertTrue(state["ready"])
        self.assertEqual(state["validated_candle_count"], 23)

    @patch("worker_shadow_monitor.requests.get")
    def test_compares_overlapping_server_and_local_candles(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "ready_sources": ["primary"],
        }
        row = [closed_minute, 100.0, 102.0, 99.0, 101.0, 5.0]
        candles = _server_candle_payload(closed_minute - 22 * 60_000)
        get.side_effect = [FakeResponse(readiness), FakeResponse(candles)]
        monitor = WorkerShadowMonitor(
            self.path, local_candles_provider=lambda: [row]
        )
        state = monitor.poll_once()
        self.assertEqual(state["local_comparison_status"], "match")
        self.assertEqual(state["local_overlap_count"], 1)
        self.assertEqual(state["local_match_count"], 1)
        self.assertEqual(state["local_mismatch_count"], 0)

    @patch("worker_shadow_monitor.requests.get")
    def test_reports_local_candle_mismatch_without_changing_server_status(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "ready_sources": ["primary"],
        }
        candles = _server_candle_payload(closed_minute - 22 * 60_000)
        get.side_effect = [FakeResponse(readiness), FakeResponse(candles)]
        local = [closed_minute, 100.0, 102.0, 99.0, 100.5, 5.0]
        monitor = WorkerShadowMonitor(
            self.path, local_candles_provider=lambda: [local]
        )
        state = monitor.poll_once()
        self.assertEqual(state["status"], "ready")
        self.assertEqual(state["local_comparison_status"], "mismatch")
        self.assertEqual(state["local_overlap_count"], 1)
        self.assertEqual(state["local_mismatch_count"], 1)
        self.assertEqual(state["local_mismatch_fields"]["close"], 1)
        self.assertEqual(state["local_mismatch_fields"]["open"], 0)
        self.assertEqual(state["local_mismatch_examples"][0]["different_fields"]["close"], {
            "server": 101.0, "local": 100.5,
        })
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_rejects_readiness_that_claims_more_candles_than_endpoint_returns(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "last_closed_open_time_ms": closed_minute,
        }
        get.side_effect = [
            FakeResponse(readiness),
            FakeResponse(_server_candle_payload(closed_minute, count=1)),
        ]
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "error")
        self.assertIn("history is insufficient", state["error"])
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_accepts_capped_candle_window_when_readiness_reports_larger_history(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 276,
            "ready": True, "upstream_connected": True,
            "ready_sources": ["primary", "backup"],
            "last_closed_open_time_ms": closed_minute,
        }
        candles = _server_candle_payload(closed_minute - 99 * 60_000, count=100)
        get.side_effect = [FakeResponse(readiness), FakeResponse(candles)]
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "ready")
        self.assertTrue(state["ready"])
        self.assertEqual(state["contiguous_closed_candles"], 276)
        self.assertEqual(state["server_candle_count"], 100)
        self.assertEqual(state["validated_candle_count"], 100)
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_rejects_ready_flag_when_upstream_is_disconnected(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": False,
            "ready_sources": [],
            "last_closed_open_time_ms": closed_minute,
        }
        get.side_effect = [
            FakeResponse(readiness),
            FakeResponse(_server_candle_payload(closed_minute - 22 * 60_000)),
        ]
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "error")
        self.assertFalse(state["ready"])
        self.assertIn("upstream connection state", state["error"])
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_rejects_wrong_symbol_and_preserves_local_feed(self, get):
        get.return_value = FakeResponse({
            "symbol": "ETH_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True,
        })
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "error")
        self.assertIn("symbol/interval mismatch", state["error"])
        self.assertTrue(state["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_failed_recheck_clears_stale_ready_state(self, get):
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "ready_sources": ["primary"],
            "last_closed_open_time_ms": closed_minute,
        }
        candles = _server_candle_payload(closed_minute - 22 * 60_000)
        get.side_effect = [
            FakeResponse(readiness), FakeResponse(candles),
            TimeoutError("network timeout"),
        ]
        first = self.monitor.poll_once()
        last_success = first["last_success_ms"]
        self.assertTrue(first["ready"])
        second = self.monitor.poll_once()
        self.assertEqual(second["status"], "error")
        self.assertFalse(second["ready"])
        self.assertFalse(second["upstream_connected"])
        self.assertEqual(second["last_success_ms"], last_success)
        self.assertTrue(second["local_trading_feed_unchanged"])

    @patch("worker_shadow_monitor.requests.get")
    def test_network_error_is_diagnostic_only(self, get):
        get.side_effect = TimeoutError("network timeout")
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "error")
        self.assertIn("network timeout", state["error"])
        self.assertTrue(state["local_trading_feed_unchanged"])


if __name__ == "__main__":
    unittest.main()
