import unittest
from types import SimpleNamespace
from ai_diagnostics import build_engine_health_report_lines


class PaperPerformanceReportTests(unittest.TestCase):
    def test_report_shows_fail_closed_evaluation_and_keeps_live_permission_off(self):
        app = SimpleNamespace(
            auto_engine=SimpleNamespace(initial_capital=8.0, closed_trades=[]),
            auto_trader_thread=None,
            read_only_market_data_worker=None,
            read_only_market_data_thread=None,
            auto_health={},
        )
        report = "\n".join(build_engine_health_report_lines(app))
        self.assertIn("ارزیابی عملکرد راهبرد آزمایشی (فقط‌خواندنی): هنوز آماده نیست", report)
        self.assertIn("معاملات بسته برای ارزیابی: 0/100 حداقل", report)
        self.assertIn("مجوز معامله واقعی: خاموش؛ این ارزیابی هیچ مجوزی صادر نمی‌کند", report)


if __name__ == "__main__":
    unittest.main()
