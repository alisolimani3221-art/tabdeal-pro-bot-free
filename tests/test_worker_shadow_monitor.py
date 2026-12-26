import json
import os
import tempfile
import time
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


class WorkerShadowMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "shadow.json")
        self.monitor = WorkerShadowMonitor(self.path)

    def tearDown(self):
        self.temp.cleanup()

    @patch("worker_shadow_monitor.requests.get")
    def test_polls_readiness_and_candles_without_touching_local_feed(self, get):
        readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23, "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "ready_sources": ["primary", "backup"],
            "last_closed_open_time_ms": 1_798_272_000_000,
            "conflict_count": 0, "source_conflict_count": 0,
            "rejected": {"primary": 0, "backup": 0},
        }
        closed_minute = (int(time.time() * 1000) // 60_000 - 1) * 60_000
        candles = {
            "symbol": "BTC_USDT", "interval": "1m",
            "candles": [{
                "open_time_ms": closed_minute, "open": 100.0,
                "high": 102.0, "low": 99.0, "close": 101.0,
                "volume": 5.0,
            }],
        }
        get.side_effect = [FakeResponse(readiness), FakeResponse(candles)]
        state = self.monitor.poll_once()
        self.assertEqual(get.call_count, 2)
        self.assertEqual(state["status"], "ready")
        self.assertTrue(state["ready"])
        self.assertEqual(state["validated_candle_count"], 1)
        self.assertTrue(state["local_trading_feed_unchanged"])
        with open(self.path, "r", encoding="utf-8") as stream:
            saved = json.load(stream)
        self.assertEqual(saved["state"]["status"], "ready")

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
    def test_network_error_is_diagnostic_only(self, get):
        get.side_effect = TimeoutError("network timeout")
        state = self.monitor.poll_once()
        self.assertEqual(state["status"], "error")
        self.assertIn("network timeout", state["error"])
        self.assertTrue(state["local_trading_feed_unchanged"])


if __name__ == "__main__":
    unittest.main()
