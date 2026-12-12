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

    def test_engine_reconnect_skips_selected_worker_owned_builder(self):
        source = Path("main.py").read_text(encoding="utf-8")
        self.assertIn(
            "coordinator.reset_after_reconnect(builder_owned_symbols={symbol})",
            source,
        )

    def test_real_reconnect_remains_owned_by_market_worker(self):
        source = Path("market_data_worker.py").read_text(encoding="utf-8")
        self.assertIn("if connected_once:", source)
        self.assertIn("self.builder.reset_after_reconnect()", source)


if __name__ == "__main__":
    unittest.main()
