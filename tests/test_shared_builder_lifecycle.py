"""Regression coverage for the shared candle builder lifecycle."""
from pathlib import Path
import unittest


class SharedBuilderLifecycleTests(unittest.TestCase):
    def test_engine_attachment_does_not_forge_a_websocket_reconnect(self):
        source = Path("main.py").read_text(encoding="utf-8")
        start = source.index("    def start_auto_paper_trader(self, entries_paused=False):")
        end = source.index("\n    def ", start + 10)
        method = source[start:end]
        reuse_start = method.index("if previous_builder is not None")
        reuse_end = method.index("else:", reuse_start)
        reuse_block = method[reuse_start:reuse_end]
        self.assertIn("builder = previous_builder", reuse_block)
        self.assertNotIn("reset_after_reconnect", reuse_block)

    def test_engine_reconnect_resets_every_coordinator_owned_builder(self):
        source = Path("main.py").read_text(encoding="utf-8")
        self.assertIn("coordinator.reset_after_reconnect()", source)
        self.assertNotIn(
            "coordinator.reset_after_reconnect(builder_owned_symbols={symbol})",
            source,
        )
        self.assertIn(
            "selected-symbol TradeCandleBuilder belongs to the coordinator",
            source,
        )


    def test_health_callback_reads_live_builder_when_ui_publishes_status(self):
        source = Path("main.py").read_text(encoding="utf-8")
        start = source.index("        def report_health(snapshot):")
        end = source.index("\n        worker = ReadOnlyMarketDataWorker(", start)
        callback = source[start:end]
        self.assertIn("def publish_current_health(_dt):", callback)
        self.assertIn("live_builder = builder.status()", callback)
        self.assertIn('getattr(self, "read_only_market_data_worker", None) is not worker', callback)
        self.assertIn("Clock.schedule_once(publish_current_health, 0)", callback)
        self.assertNotIn("lambda _dt, value=message", callback)

    def test_real_reconnect_remains_owned_by_market_worker(self):
        source = Path("market_data_worker.py").read_text(encoding="utf-8")
        self.assertIn("if connected_once:", source)
        self.assertIn("self.builder.reset_after_reconnect()", source)


if __name__ == "__main__":
    unittest.main()
