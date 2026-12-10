import json
import os
import tempfile
import unittest

from market_monitor_intent import (
    save_market_monitor_intent, load_market_monitor_intent,
    clear_market_monitor_intent, read_only_monitor_intent_mode,
)


class MarketMonitorIntentTests(unittest.TestCase):
    def test_read_only_button_persists_read_only_unless_sharing_paper_worker(self):
        self.assertEqual(read_only_monitor_intent_mode(False), "read_only")
        self.assertEqual(read_only_monitor_intent_mode(True), "paper_monitor")
        for invalid in (None, 0, 1, "true"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                read_only_monitor_intent_mode(invalid)

    def test_round_trip_persists_only_explicit_paper_monitor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "monitor-intent.json")
            saved = save_market_monitor_intent(path, "BTC_USDT")
            self.assertEqual(saved["mode"], "paper")
            self.assertEqual(load_market_monitor_intent(path)["symbol"], "BTC_USDT")
            self.assertTrue(clear_market_monitor_intent(path))
            self.assertIsNone(load_market_monitor_intent(path))

    def test_read_only_mode_round_trip_and_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "monitor-intent.json")
            saved = save_market_monitor_intent(path, "ETH_USDT", mode="read_only")
            self.assertEqual(saved["mode"], "read_only")
            loaded = load_market_monitor_intent(path)
            self.assertEqual(loaded, {
                "schema": 1, "mode": "read_only", "symbol": "ETH_USDT"
            })
            self.assertTrue(clear_market_monitor_intent(path))
            self.assertIsNone(load_market_monitor_intent(path))

    def test_explicit_stopped_mode_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "monitor-intent.json")
            saved = save_market_monitor_intent(path, "BTC_USDT", mode="stopped")
            self.assertEqual(saved["mode"], "stopped")
            self.assertEqual(load_market_monitor_intent(path)["mode"], "stopped")

    def test_rejects_live_mode_and_malformed_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "monitor-intent.json")
            for symbol in ("BTC/USDT", "", "BTC_USD", "../BTC_USDT"):
                with self.subTest(symbol=symbol):
                    with self.assertRaises(ValueError):
                        save_market_monitor_intent(path, symbol)
            with self.assertRaises(ValueError):
                save_market_monitor_intent(path, "BTC_USDT", mode="live")
            self.assertFalse(os.path.exists(path))

    def test_corrupt_or_unsupported_intent_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "monitor-intent.json")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("{broken")
            self.assertIsNone(load_market_monitor_intent(path))
            with open(path, "w", encoding="utf-8") as stream:
                json.dump({"schema": 99, "mode": "paper", "symbol": "BTC_USDT"}, stream)
            self.assertIsNone(load_market_monitor_intent(path))


if __name__ == "__main__":
    unittest.main()
