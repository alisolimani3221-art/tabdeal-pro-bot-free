import unittest
from unittest.mock import patch

import tabdeal_candle_endpoint_probe as probe


class CloudflareSnapshotProbeTests(unittest.TestCase):
    def test_rejects_invalid_timeouts_before_network(self):
        for value in (0, -1, 10.1, True, "bad", None):
            with self.subTest(timeout=value):
                with self.assertRaises(ValueError):
                    probe.probe(timeout=value)

    def test_uses_isolated_builder_and_authoritative_server_feed(self):
        builder = type("Builder", (), {"status": lambda self: {"ready": True}})()
        health = {
            "ready": True,
            "upstream_connected": True,
            "closed_candles": 23,
            "builder_status": {"ready": True},
            "last_error": "",
        }

        class FakeFeed:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
            def poll_once(self):
                return health

        with patch("market_candles.TradeCandleBuilder", return_value=builder) as make_builder, \
             patch("server_candle_feed.ServerCandleFeed", FakeFeed):
            report = probe.probe(timeout=2)

        make_builder.assert_called_once_with("BTC_USDT", max_candles=2000)
        self.assertEqual(report["status"], "validated_server_snapshot")
        self.assertEqual(report["source"], "cloudflare_worker_https")
        self.assertFalse(report["local_fallback"])
        self.assertFalse(report["phone_websocket"])
        self.assertFalse(report["live_orders"])
        self.assertEqual(report["results"][0]["rows"], 23)
        self.assertTrue(report["results"][0]["valid"])

    def test_unready_server_snapshot_fails_closed(self):
        health = {
            "ready": False,
            "upstream_connected": True,
            "closed_candles": 8,
            "builder_status": {"ready": False},
            "last_error": "history warming",
        }

        class FakeFeed:
            def __init__(self, **kwargs):
                pass
            def poll_once(self):
                return health

        with patch("market_candles.TradeCandleBuilder") as make_builder, \
             patch("server_candle_feed.ServerCandleFeed", FakeFeed):
            report = probe.probe(timeout=3)

        self.assertEqual(report["status"], "server_snapshot_not_ready")
        self.assertFalse(report["results"][0]["valid"])
        self.assertEqual(report["results"][0]["rows"], 8)
        self.assertIn("history warming", report["results"][0]["detail"])
        self.assertFalse(report["local_fallback"])
        self.assertFalse(report["phone_websocket"])
        self.assertFalse(report["live_orders"])


if __name__ == "__main__":
    unittest.main()
