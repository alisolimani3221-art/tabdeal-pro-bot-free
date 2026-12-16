import unittest
from paper_performance_evaluator import evaluate_paper_performance


def trade(pnl, day, **extra):
    return dict({"net_pnl": pnl, "closed_at_utc": "2026-01-%02dT12:00:00Z" % day,
                 "risk_budget": 0.01, "risk_limit": 0.02, "stop": 99.0}, **extra)


class PaperPerformanceEvaluatorTests(unittest.TestCase):
    def test_empty_history_never_passes_or_authorizes_live_trading(self):
        result = evaluate_paper_performance([])
        self.assertFalse(result["ready_for_manual_review"])
        self.assertFalse(result["live_trading_authorized"])
        self.assertEqual(result["closed_trades"], 0)

    def test_requires_100_trades_and_30_days(self):
        rows = [trade(0.02, 1 + (i % 31)) for i in range(99)]
        result = evaluate_paper_performance(rows, audit={
            "risk_checks_total": 99, "risk_checks_passed": 99,
            "duplicate_orders": 0, "invalid_data_trades": 0,
        })
        self.assertFalse(result["checks"]["minimum_trades"])
        self.assertFalse(result["ready_for_manual_review"])

    def test_missing_audit_counters_fail_closed(self):
        rows = [trade(0.02, 1 + (i % 31)) for i in range(100)]
        result = evaluate_paper_performance(rows)
        self.assertIsNone(result["risk_compliance_percent"])
        self.assertIsNone(result["duplicate_orders"])
        self.assertFalse(result["checks"]["risk_compliance"])
        self.assertFalse(result["checks"]["no_duplicate_orders"])

    def test_drawdown_and_profit_factor_are_computed_from_net_pnl(self):
        rows = [
            {"net_pnl": 1.0, "closed_at_utc": "2026-01-01T00:00:00Z"},
            {"net_pnl": -0.5, "closed_at_utc": "2026-01-31T00:00:00Z"},
        ]
        result = evaluate_paper_performance(rows, initial_capital=10)
        self.assertAlmostEqual(result["profit_factor"], 2.0)
        self.assertAlmostEqual(result["max_drawdown_percent"], 0.5 / 11 * 100)

    def test_malformed_trade_is_not_silently_counted(self):
        result = evaluate_paper_performance([{"net_pnl": "NaN"}])
        self.assertEqual(result["malformed_trades"], 1)
        self.assertFalse(result["ready_for_manual_review"])

    def test_only_all_passed_metrics_can_reach_manual_review(self):
        rows = [trade(0.02, 1 + (i % 31)) for i in range(100)]
        result = evaluate_paper_performance(rows, audit={
            "risk_checks_total": 100, "risk_checks_passed": 100,
            "duplicate_orders": 0, "invalid_data_trades": 0,
        })
        self.assertTrue(result["ready_for_manual_review"])
        self.assertFalse(result["live_trading_authorized"])


if __name__ == "__main__":
    unittest.main()
