import json
import tempfile
import unittest
from pathlib import Path

from market_data_worker import ReadOnlyMarketDataWorker
from candle_archive import count_closed_candles


class ReadOnlyMarketDataWorkerTests(unittest.TestCase):
    def test_worker_is_explicitly_read_only_and_does_not_require_paper_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            status = worker.status()
            self.assertEqual(status["mode"], "read_only_market_data")
            self.assertFalse(status["live_orders"])
            self.assertFalse(status["paper_execution"])
            self.assertEqual(worker.builder.symbol, "BTC_USDT")

    def test_rejects_other_symbols_and_non_trade_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            other = json.dumps({"trade": {
                "symbol": "ETH_USDT", "price": "3000",
                "quantity": "0.1", "timestamp": 1795880000,
            }})
            self.assertEqual(worker.process_message(other)["reason"], "symbol_mismatch")
            self.assertEqual(
                worker.process_message(json.dumps({"type": "heartbeat"}))["reason"],
                "non_trade_event",
            )
            self.assertEqual(worker.status()["valid_market_trades"], 0)

    def test_rejects_stale_market_data_without_refreshing_trade_count(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = ReadOnlyMarketDataWorker(
                "BTC_USDT", str(Path(directory) / "candles.sqlite3")
            )
            frame = json.dumps({"trade": {
                "symbol": "BTC_USDT", "price": "68000",
                "quantity": "0.01", "timestamp": 1700000000,
            }})
            result = worker.process_message(frame, now_ms=1800000000000)
            self.assertEqual(result["reason"], "stale_trade")
            self.assertEqual(worker.status()["valid_market_trades"], 0)

    def test_no_paper_or_order_execution_dependencies(self):
        import inspect
        import market_data_worker
        source = inspect.getsource(market_data_worker)
        forbidden = (
            "PaperTradingEngine", "MultiSymbolPaperCoordinator",
            "submit_order", "create_order", "process_scan",
            "coordinator_session", "api_secret",
        )
        for token in forbidden:
            self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
