import unittest
from pathlib import Path


class ServerOnlyIntegrationTests(unittest.TestCase):
    def test_foreground_collector_is_server_only_and_never_imports_local_candles(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def start_read_only_market_data(self):")
        end = main.index("    def stop_read_only_market_data", start)
        method = main[start:end]
        self.assertIn("ServerCandleFeed(", method)
        self.assertNotIn("ReadOnlyMarketDataWorker(", method)
        self.assertNotIn("load_candle_cache(", method)
        self.assertNotIn("load_latest_contiguous_candles(", method)
        self.assertIn('self.auto_candle_archive_path = None', method)
        self.assertIn('self.auto_candle_cache_path = None', method)

    def test_paper_runner_dispatches_to_server_only_path_before_legacy_socket_code(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def _paper_stream_worker(self, symbol, builder, engine):")
        end = main.index("    def update_live_price_chart", start)
        method = main[start:end]
        dispatch = method.index("return self._server_only_paper_stream_worker(symbol, builder, engine)")
        legacy_socket = method.find("import websocket")
        self.assertGreaterEqual(legacy_socket, 0)
        self.assertLess(dispatch, legacy_socket)
        self.assertIn("def _server_only_paper_stream_worker", method)
        self.assertIn("android_websocket_disabled=True", method)
        self.assertIn("local_candle_fallback=False", method)

    def test_server_runner_uses_only_validated_worker_snapshots(self):
        feed = Path("server_candle_feed.py").read_text(encoding="utf-8")
        self.assertIn("WORKER_BASE_URL", feed)
        self.assertIn("/readiness", feed)
        self.assertIn("/candles?interval=1m", feed)
        self.assertIn("validate_closed_candles(", feed)
        self.assertIn("self.builder.current = None", feed)
        self.assertNotIn("BROADCAST_URL", feed)
        self.assertNotIn("import websocket", feed.lower())

    def test_standby_service_uses_the_same_server_feed_without_local_archive(self):
        service = Path("services/marketdata.py").read_text(encoding="utf-8")
        self.assertIn("from server_candle_feed import ServerCandleFeed", service)
        self.assertNotIn("ReadOnlyMarketDataWorker", service)
        self.assertNotIn("load_latest_contiguous_candles", service)
        self.assertNotIn("candle_archive", service)

    def test_background_service_config_contains_no_local_candle_paths(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def _market_service_config(self):")
        end = main.index("    def _write_market_service_start_status", start)
        method = main[start:end]
        self.assertIn('"symbol": symbol', method)
        self.assertIn('"heartbeat_path"', method)
        self.assertIn('"lock_path"', method)
        self.assertNotIn('"archive_path"', method)
        self.assertNotIn('"cache_path"', method)


if __name__ == "__main__":
    unittest.main()
