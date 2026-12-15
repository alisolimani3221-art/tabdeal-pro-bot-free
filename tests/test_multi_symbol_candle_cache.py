import os
import tempfile
import threading
import unittest

from candle_history import load_candle_cache
from multi_symbol_candle_cache import MultiSymbolCandleCache


class MultiSymbolCandleCacheTests(unittest.TestCase):
    def trade(self, symbol, minute, second=2, price=100):
        return {"symbol": symbol, "timestamp_ms": minute * 60000 + second * 1000,
                "price": price, "quantity": 1.0}

    def test_caches_five_allowed_markets_independently_across_restart(self):
        symbols = {"BTC_USDT", "ETH_USDT", "XRP_USDT", "BNB_USDT", "SOL_USDT"}
        prices = {
            "BTC_USDT": 100.0, "ETH_USDT": 200.0, "XRP_USDT": 300.0,
            "BNB_USDT": 400.0, "SOL_USDT": 500.0,
        }
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, symbols)
            for minute in range(100, 123):
                for symbol, price in prices.items():
                    cache.add_trade(
                        self.trade(symbol, minute, price=price),
                        (minute + 1) * 60000,
                    )
            for symbol in symbols:
                self.assertTrue(os.path.isfile(os.path.join(directory, symbol + ".json")))

            # Simulate a process restart: a fresh cache instance must restore
            # each symbol's own contiguous closed history, never cross-assign.
            restored = MultiSymbolCandleCache(directory, symbols)
            for symbol, price in prices.items():
                path = os.path.join(directory, symbol + ".json")
                rows = load_candle_cache(path, symbol, 124 * 60000)
                self.assertGreaterEqual(len(rows), 20)
                self.assertEqual(rows[-1][4], price)
                result = restored.add_trade(
                    self.trade(symbol, 122, second=30, price=price),
                    123 * 60000,
                )
                self.assertTrue(result["accepted"])
                self.assertFalse(result["gap_detected"])
                self.assertGreaterEqual(result["closed_candles"], 20)

            # A second instance must not have mixed symbol histories.
            for symbol, price in prices.items():
                self.assertEqual(
                    restored.builders[symbol].closed[-1][4], price
                )

    def test_builder_adapter_persists_and_restores_only_its_symbol(self):
        symbols = {"BTC_USDT", "ETH_USDT"}
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, symbols)
            btc = cache.builder_for("BTC_USDT")
            eth = cache.builder_for("ETH_USDT")
            for minute in range(100, 124):
                self.assertTrue(btc.add_trade(
                    self.trade("BTC_USDT", minute, price=100.0)
                )["accepted"])
                self.assertTrue(eth.add_trade(
                    self.trade("ETH_USDT", minute, price=200.0)
                )["accepted"])

            btc_path = os.path.join(directory, "BTC_USDT.json")
            eth_path = os.path.join(directory, "ETH_USDT.json")
            self.assertTrue(os.path.isfile(btc_path))
            self.assertTrue(os.path.isfile(eth_path))

            restored = MultiSymbolCandleCache(directory, symbols)
            btc_restored = restored.builder_for("BTC_USDT")
            eth_restored = restored.builder_for("ETH_USDT")
            self.assertGreaterEqual(len(btc_restored.closed), 20)
            self.assertGreaterEqual(len(eth_restored.closed), 20)
            self.assertEqual(btc_restored.closed[-1][4], 100.0)
            self.assertEqual(eth_restored.closed[-1][4], 200.0)
            self.assertEqual(
                btc_restored.closed[-1][0], eth_restored.closed[-1][0]
            )

    def test_builder_adapter_persists_watermark_finalized_candle(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            builder = cache.builder_for("BTC_USDT")
            for minute in range(100, 123):
                builder.add_trade(self.trade("BTC_USDT", minute))
            result = builder.finalize_due(
                watermark_ms=124 * 60_000, grace_ms=30_000
            )
            self.assertTrue(result["finalized"])
            rows = load_candle_cache(
                os.path.join(directory, "BTC_USDT.json"),
                "BTC_USDT", now_ms=124 * 60_000,
            )
            self.assertEqual(rows[-1][0], 122 * 60_000)

    def test_finalize_due_serializes_with_concurrent_trade_ingestion(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            builder = cache.builder_for("BTC_USDT")
            for minute in range(100, 123):
                builder.add_trade(self.trade("BTC_USDT", minute))

            started = threading.Event()
            completed = threading.Event()
            outcome = {}

            def finalize():
                started.set()
                outcome["result"] = builder.finalize_due(
                    watermark_ms=124 * 60_000, grace_ms=30_000
                )
                completed.set()

            # Hold the cache's shared lock as if another thread were adding a
            # broadcast trade. Finalization must wait rather than mutate the
            # same TradeCandleBuilder concurrently.
            with cache.lock:
                worker = threading.Thread(target=finalize)
                worker.start()
                self.assertTrue(started.wait(1.0))
                self.assertFalse(completed.wait(0.05))

            worker.join(1.0)
            self.assertFalse(worker.is_alive())
            self.assertTrue(completed.is_set())
            self.assertTrue(outcome["result"]["finalized"])

    def test_builder_adapter_invalidates_cached_history_on_confirmed_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            builder = cache.builder_for("BTC_USDT")
            for minute in range(100, 123):
                builder.add_trade(self.trade("BTC_USDT", minute))
            active_path = os.path.join(directory, "BTC_USDT.json")
            self.assertTrue(os.path.isfile(active_path))

            # A missing-minute gap must archive, not reuse, the old cache.
            result = builder.add_trade(self.trade("BTC_USDT", 125))
            self.assertTrue(result["gap_detected"])
            self.assertFalse(os.path.exists(active_path))
            archives = [
                name for name in os.listdir(directory)
                if name.startswith("BTC_USDT.json.archive-")
            ]
            self.assertEqual(len(archives), 1)

    def test_ignores_unlisted_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            result = cache.add_trade(self.trade("DOGE_USDT", 100))
            self.assertEqual(result["reason"], "symbol_not_allowed")
            self.assertEqual(os.listdir(directory), [])

    def test_corrupt_cache_is_archived_and_never_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "BTC_USDT.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not valid json")
            cache = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            result = cache.add_trade(self.trade("BTC_USDT", 100), 101 * 60000)
            self.assertTrue(result["accepted"])
            self.assertFalse(os.path.exists(path))
            archives = [
                name for name in os.listdir(directory)
                if name.startswith("BTC_USDT.json.archive-")
            ]
            self.assertEqual(len(archives), 1)
            with open(os.path.join(directory, archives[0]), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "{not valid json")
            self.assertEqual(len(cache.builders["BTC_USDT"].closed), 0)

    def test_restored_cache_is_invalidated_on_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            for minute in range(100, 123):
                cache.add_trade(self.trade("BTC_USDT", minute), (minute + 1) * 60000)
            cache2 = MultiSymbolCandleCache(directory, {"BTC_USDT"})
            result = cache2.add_trade(self.trade("BTC_USDT", 125), 126 * 60000)
            self.assertTrue(result["gap_detected"])
            self.assertEqual(result["closed_candles"], 21)
            self.assertFalse(result["ready"])
            active_path = os.path.join(directory, "BTC_USDT.json")
            self.assertFalse(os.path.exists(active_path))
            archives = [
                name for name in os.listdir(directory)
                if name.startswith("BTC_USDT.json.archive-")
            ]
            self.assertEqual(len(archives), 1)
            archived_path = os.path.join(directory, archives[0])
            archived = load_candle_cache(
                archived_path, "BTC_USDT", 126 * 60000
            )
            self.assertGreaterEqual(len(archived), 20)


if __name__ == "__main__":
    unittest.main()
