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

    def test_server_feed_starts_with_an_empty_builder_not_old_local_history(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def start_read_only_market_data(self):")
        end = main.index("    def stop_read_only_market_data", start)
        method = main[start:end]
        self.assertIn("builder = TradeCandleBuilder(symbol, max_candles=2000)", method)
        self.assertNotIn("previous_builder", method)
        self.assertIn("first valid Worker snapshot is the only source", method)

    def test_startup_status_uses_server_builder_readiness(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def start_auto_paper_trader(self, entries_paused=False):")
        end = main.index("    def _stop_auto_worker", start)
        method = main[start:end]
        self.assertIn('startup_builder_status.get("ready") is True', method)
        self.assertIn("server_history_note", method)
        self.assertNotIn("auto_multi_symbol_coordinator", method)

    def test_paper_runner_has_no_phone_socket_or_local_fallback(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def _paper_stream_worker(self, symbol, builder, engine):")
        end = main.index("    def update_live_price_chart", start)
        method = main[start:end]
        self.assertIn("return self._server_only_paper_stream_worker(symbol, builder, engine)", method)
        self.assertNotIn("import websocket", method)
        self.assertNotIn("BROADCAST_URL", method)
        self.assertIn("def _server_only_paper_stream_worker", main)
        self.assertIn("android_websocket_disabled=True", main)
        self.assertIn("local_candle_fallback=False", main)

    def test_first_valid_server_snapshot_is_not_misclassified_as_a_data_gap(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("    def _server_only_paper_stream_worker(self, symbol, builder, engine):")
        end = main.index("    def _paper_stream_worker(self, symbol, builder, engine):", start)
        method = main[start:end]
        self.assertIn("has_seen_valid_snapshot = False", method)
        self.assertIn("if has_seen_valid_snapshot and not snapshot_recent:", method)
        self.assertIn("has_seen_valid_snapshot = True", method)
        self.assertLess(
            method.index("has_seen_valid_snapshot = True"),
            method.index("if data_gap_pending:"),
        )
        self.assertIn("self.update_technical_labels(value)", method)

    def test_server_feed_user_agent_matches_app_version(self):
        feed = Path("server_candle_feed.py").read_text(encoding="utf-8")
        diagnostics = Path("ai_diagnostics.py").read_text(encoding="utf-8")
        self.assertIn("TabdealFuturesAnalyzer/1.171", feed)
        self.assertIn('APP_VERSION = "1.171"', diagnostics)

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

    def test_worker_shadow_diagnostics_never_read_local_candles(self):
        main = Path("main.py").read_text(encoding="utf-8")
        start = main.index("# Read-only Worker diagnostics.")
        end = main.index("# Restore the saved mode.", start)
        startup = main[start:end]
        self.assertIn("WorkerShadowMonitor(shadow_path)", startup)
        self.assertNotIn("local_candles_provider", startup)
        self.assertNotIn("load_latest_contiguous_candles", startup)

    def test_active_app_reports_standby_service_as_waiting_not_disconnected(self):
        diagnostics = Path("ai_diagnostics.py").read_text(encoding="utf-8")
        self.assertIn('waiting_for_app = status.get("state") == "app_process_alive"', diagnostics)
        self.assertIn('"standby_waiting_for_app" if waiting_for_app', diagnostics)
        self.assertIn("در حالت آماده‌باش برقرار نمی‌شود", diagnostics)
        self.assertIn("پس از تحویل کار به سرویس بررسی می‌شود", diagnostics)


    def test_manual_candle_recovery_probe_uses_authoritative_cloudflare_snapshot(self):
        probe = Path("tabdeal_candle_endpoint_probe.py").read_text(encoding="utf-8")
        self.assertIn("from server_candle_feed import REQUIRED_CANDLES, ServerCandleFeed", probe)
        self.assertIn("feed.poll_once()", probe)
        self.assertIn('"source": "cloudflare_worker_https"', probe)
        self.assertIn('"local_fallback": False', probe)
        self.assertIn('"phone_websocket": False', probe)
        self.assertNotIn("api1.tabdeal.org", probe)
        self.assertNotIn("continuousKlines", probe)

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
