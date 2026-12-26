import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class TabdealApiContractTests(unittest.TestCase):
    def read(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_android_app_does_not_call_unsupported_candle_or_ticker_paths(self):
        source = self.read("main.py")
        self.assertNotIn("/klines", source)
        self.assertNotIn("/ticker/24hr", source)
        self.assertNotIn("fapi.binance.com", source)

    def test_all_market_monitors_use_tabdeal_futures_api(self):
        for name in ("main.py", "multi_bot.py", "server_paper_trader.py"):
            with self.subTest(name=name):
                source = self.read(name)
                self.assertIn("api1.tabdeal.org/r/fapi/v1", source)
                self.assertNotIn("fapi.binance.com", source)

    def test_multimarket_monitor_uses_exchange_info_and_depth(self):
        source = self.read("multi_bot.py")
        self.assertIn("/exchangeInfo", source)
        self.assertIn("/depth", source)

    def test_android_paper_simulator_uses_server_candles_only(self):
        source = self.read("main.py")
        feed = self.read("server_candle_feed.py")
        self.assertIn("ServerCandleFeed", source)
        self.assertIn("PaperTradingEngine", source)
        self.assertIn("analyze_live_one_minute(candles)", source)
        self.assertIn("engine.process_scan([technical])", source)
        self.assertIn("local_candle_fallback=False", source)
        self.assertIn("android_websocket_disabled=True", source)
        self.assertIn("validate_closed_candles", feed)
        self.assertIn("restore_closed_candles(closed)", feed)
        self.assertIn("Fail closed", feed)
        self.assertNotIn("ReadOnlyMarketDataWorker", source)
        self.assertNotIn("BROADCAST_URL", source)
        self.assertNotIn("parse_trade_message", source)
        self.assertIn("هیچ سفارش واقعی ارسال نمی‌شود", source)

    def test_paper_worker_publishes_server_feed_health(self):
        source = self.read("main.py")
        diagnostics = self.read("ai_diagnostics.py")
        self.assertIn('worker_phase="server_only_scanning"', source)
        self.assertIn('worker_phase="waiting_for_server_candles"', source)
        self.assertIn("server_only=True", source)
        self.assertIn("upstream_connected=True", source)
        self.assertIn('"health": _engine_health(app, worker_alive)', diagnostics)
        self.assertIn("WAITING_FOR_SELECTED_SYMBOL_TRADE", diagnostics)
        self.assertIn("SELECTED_SYMBOL_STALE", diagnostics)

    def test_observed_trade_schema_and_candle_safety_are_documented(self):
        doc = self.read("TRADE_STREAM_SCHEMA.md")
        source = self.read("main.py")
        candle_code = self.read("market_candles.py")
        self.assertIn("side_name", doc)
        self.assertIn("updated", doc)
        self.assertIn("one-minute", doc.lower())
        self.assertIn("data gap", doc.lower())
        self.assertIn("discard_next_close", candle_code)
        self.assertIn("TradeCandleBuilder", source)
        self.assertIn("هیچ سفارش واقعی ارسال نمی‌شود", source)

    def test_ci_fails_when_redacted_trade_stream_probe_is_silent(self):
        workflow = self.read(".github/workflows/android.yml")
        self.assertIn("Read-only Tabdeal trade broadcast probe", workflow)
        # Only the supplementary all-symbol depth scan may be non-blocking.
        scan_start = workflow.index("Live read-only scan of every active futures order book")
        scan_end = workflow.index("Upload live market scan report", scan_start)
        scan_step = workflow[scan_start:scan_end]
        self.assertIn("continue-on-error: true", scan_step)
        trade_start = workflow.index("Read-only Tabdeal trade broadcast probe")
        trade_end = workflow.index("Upload redacted trade-stream probe report", trade_start)
        trade_step = workflow[trade_start:trade_end]
        self.assertNotIn("continue-on-error: true", trade_step)
        self.assertIn('if report["messages"] == 0:', workflow)
        self.assertIn('if report["valid_trades"] == 0:', workflow)
        self.assertIn("trade-stream-probe-report.json", workflow)
        self.assertIn("Upload redacted trade-stream probe report", workflow)

    def test_android_runner_has_no_phone_websocket_and_uses_server_feed(self):
        source = self.read("main.py")
        feed = self.read("server_candle_feed.py")
        self.assertIn("ServerCandleFeed", source)
        self.assertIn("            self.poll_once()", feed)
        self.assertIn("readiness", feed)
        self.assertIn("candles?interval=1m", feed)
        self.assertIn("restore_closed_candles(closed)", feed)
        self.assertIn("android_websocket_disabled=True", source)
        self.assertNotIn("ReadOnlyMarketDataWorker", source)
        self.assertNotIn("BROADCAST_URL", source)
        self.assertNotIn("websocket.WebSocket(", source)
        self.assertNotIn("shared_market_worker.add_event_listener", source)

    def test_public_trade_probe_uses_observed_plain_text_symbol_subscription(self):
        source = self.read("trade_stream_probe.py")
        self.assertIn("BROADCAST_URL", source)
        self.assertIn("ws.send(symbol)", source)
        self.assertIn("plain-text market symbol", source)
        self.assertNotIn("api_secret", source.lower())
        self.assertNotIn("api_key", source.lower())
        self.assertNotIn("new_order", source.lower())
        self.assertNotIn("create_order", source.lower())

    def test_all_runtime_components_are_read_only_and_have_no_credentials(self):
        # The Android UI may collect credentials for its separate, explicitly
        # requested read-only account gateway. Public market monitors and paper
        # trading engines must remain credential-free.
        credential_free = ("multi_bot.py", "server_paper_trader.py",
                           "trade_stream_probe.py", "paper_trader.py")
        for name in credential_free:
            source = self.read(name).lower()
            with self.subTest(name=name):
                self.assertNotIn("api_key", source)
                self.assertNotIn("api_secret", source)

        # No runtime component may expose order-creation code or HTTP writes.
        for name in ("main.py", "multi_bot.py", "server_paper_trader.py",
                     "trade_stream_probe.py", "paper_trader.py"):
            source = self.read(name).lower()
            with self.subTest(name=name):
                self.assertNotIn("new_order", source)
                self.assertNotIn("create_order", source)
                self.assertNotRegex(source, r"\b(?:requests|session|self\.session)\.(?:post|put|delete)\s*\(")

    def test_private_account_client_uses_signed_read_gateway_and_is_get_only(self):
        source = self.read("tabdeal_account.py").lower()
        self.assertIn('read_base_url = "https://api1.tabdeal.org/r/fapi"', source)
        self.assertIn('"/v3/account"', source)
        self.assertIn('"/v3/positionrisk"', source)
        self.assertIn('"x-mbx-apikey"', source)
        self.assertNotRegex(source, r"\.(post|put|delete)\s*\(")
        self.assertNotIn("open(", source)
        self.assertNotIn("settings.json", source)
        self.assertNotIn("new_order", source)
        self.assertNotIn("create_order", source)

    def test_server_monitor_does_not_create_paper_trading_signals_or_orders(self):
        source = self.read("server_paper_trader.py")
        self.assertIn("/depth", source)
        self.assertNotIn("/klines", source)
        self.assertNotIn("PaperTradingEngine", source)
        self.assertNotIn("new_order", source)
        self.assertNotIn("create_order", source)

    def test_docker_monitor_is_hardened_and_runs_non_root(self):
        compose = self.read("docker-compose.paper.yml")
        dockerfile = self.read("Dockerfile.paper")
        self.assertIn("read_only: true", compose)
        self.assertIn("cap_drop:", compose)
        self.assertIn("no-new-privileges:true", compose)
        self.assertIn("mem_limit:", compose)
        self.assertIn("USER trader", dockerfile)

    def test_docker_monitor_does_not_advertise_unused_paper_settings(self):
        compose = self.read("docker-compose.paper.yml")
        self.assertIn("tabdeal-market-monitor", compose)
        self.assertNotIn("PAPER_CAPITAL_USDT", compose)
        self.assertNotIn("PAPER_STATE_PATH", compose)

    def test_app_and_buildozer_versions_match(self):
        app = self.read("main.py")
        spec = self.read("buildozer.spec")
        app_version = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', app, re.M)
        package_version = re.search(r'^version\s*=\s*(\S+)', spec, re.M)
        self.assertIsNotNone(app_version)
        self.assertIsNotNone(package_version)
        self.assertEqual(app_version.group(1), package_version.group(1))


if __name__ == "__main__":
    unittest.main()
