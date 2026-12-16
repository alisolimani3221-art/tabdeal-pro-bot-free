import unittest
from paper_performance_evaluator import evaluate_paper_performance


def trade(pnl, day, seq=None, **extra):
    return dict({"net_pnl": pnl, "closed_at_utc": "2026-01-%02dT12:00:00Z" % day,
                 "symbol": "BTC_USDT", "entry_audit_version": 1,
                 "entry_data_validated": True,
                 "entry_candle_open_time": str(seq if seq is not None else day),
                 "risk_budget": 0.01, "risk_limit": 0.02, "leverage": 1,
                 "entry_time_utc": "2026-01-%02dT11:59:00Z" % day,
                 "stop": 99.0}, **extra)


class PaperPerformanceEvaluatorTests(unittest.TestCase):
    def test_empty_history_never_passes_or_authorizes_live_trading(self):
        result = evaluate_paper_performance([])
        self.assertFalse(result["ready_for_manual_review"])
        self.assertFalse(result["live_trading_authorized"])
        self.assertEqual(result["closed_trades"], 0)

    def test_requires_100_trades_and_30_days(self):
        rows = [trade(0.02, 1 + (i % 31), seq=i + 1) for i in range(99)]
        result = evaluate_paper_performance(rows, audit={
            "risk_checks_total": 99, "risk_checks_passed": 99,
            "duplicate_orders": 0, "invalid_data_trades": 0, "open_position": False,
        })
        self.assertFalse(result["checks"]["minimum_trades"])
        self.assertFalse(result["ready_for_manual_review"])

    def test_missing_audit_counters_fail_closed(self):
        rows = [trade(0.02, 1 + (i % 31), seq=i + 1) for i in range(100)]
        result = evaluate_paper_performance(rows)
        self.assertIsNone(result["risk_compliance_percent"])
        self.assertEqual(result["duplicate_orders"], 0)
        self.assertFalse(result["checks"]["risk_compliance"])
        self.assertTrue(result["checks"]["no_duplicate_orders"])

    def test_drawdown_and_profit_factor_are_computed_from_net_pnl(self):
        # Deliberately reverse storage order; drawdown must use closed timestamps.
        rows = [
            trade(-0.5, 31, seq=2),
            trade(1.0, 1, seq=1),
        ]
        result = evaluate_paper_performance(rows, initial_capital=10, audit={
            "risk_checks_total": 2, "risk_checks_passed": 2,
            "duplicate_orders": 0, "invalid_data_trades": 0,
            "open_position": False,
        })
        self.assertAlmostEqual(result["profit_factor"], 2.0)
        self.assertAlmostEqual(result["max_drawdown_percent"], 0.5 / 11 * 100)

    def test_malformed_trade_is_not_silently_counted(self):
        result = evaluate_paper_performance([{
            "net_pnl": "NaN", "entry_audit_version": 1,
            "entry_data_validated": True, "entry_candle_open_time": "1",
            "symbol": "BTC_USDT",
        }])
        self.assertEqual(result["malformed_trades"], 1)
        self.assertFalse(result["ready_for_manual_review"])

    def test_only_all_passed_metrics_can_reach_manual_review(self):
        rows = [trade(0.02, 1 + (i % 31), seq=i + 1) for i in range(100)]
        result = evaluate_paper_performance(rows, audit={
            "risk_checks_total": 100, "risk_checks_passed": 100,
            "duplicate_orders": 0, "invalid_data_trades": 0,
            "open_position": False,
        })
        self.assertTrue(result["ready_for_manual_review"])
        self.assertFalse(result["live_trading_authorized"])

    def test_legacy_trades_are_excluded_until_they_have_audit_evidence(self):
        rows = [{"net_pnl": 1.0, "closed_at_utc": "2026-01-01T00:00:00Z"}]
        result = evaluate_paper_performance(rows)
        self.assertEqual(result["closed_trades"], 0)
        self.assertEqual(result["legacy_unverified_trades"], 1)
        self.assertFalse(result["ready_for_manual_review"])

    def test_any_rejected_risk_gate_blocks_manual_review(self):
        rows = [trade(0.02, 1 + (i % 31), seq=i + 1) for i in range(100)]
        result = evaluate_paper_performance(rows, audit={
            "risk_checks_total": 101, "risk_checks_passed": 100,
            "duplicate_orders": 0, "invalid_data_trades": 0,
            "open_position": False,
        })
        self.assertAlmostEqual(result["risk_compliance_percent"], 100 * 100 / 101)
        self.assertFalse(result["checks"]["risk_compliance"])
        self.assertFalse(result["ready_for_manual_review"])

    def test_missing_trade_timestamps_are_not_qualified(self):
        row = trade(0.1, 1, seq=1)
        row.pop("entry_time_utc")
        result = evaluate_paper_performance([row], audit={
            "risk_checks_total": 1, "risk_checks_passed": 1,
            "duplicate_orders": 0, "invalid_data_trades": 0,
            "open_position": False,
        })
        self.assertEqual(result["malformed_trades"], 1)
        self.assertEqual(result["closed_trades"], 0)
        self.assertFalse(result["ready_for_manual_review"])


if __name__ == "__main__":
    unittest.main()
