import unittest
from datetime import datetime, timezone

from paper_risk_diagnostics import build_paper_risk_diagnostic_lines


def snapshot(cash=7.92, daily_start=8.0, capital=8.0,
             daily_date="2026-11-28", daily_pct=1.0, max_pct=3.0):
    return {
        "initial_capital": capital,
        "cash": cash,
        "daily_start_equity": daily_start,
        "daily_loss_percent": daily_pct,
        "max_loss_percent": max_pct,
        "daily_loss_limit_usdt": 3.0,
        "max_trade_loss_usdt": 1.0,
        "daily_loss_date": daily_date,
        "position": None,
        "halted": True,
        "halt_reason": "EMERGENCY_STOP",
        "halt_detail": "operator requested emergency stop",
        "fee_rate": 0.0005,
        "slippage_rate": 0.0002,
    }


class PaperRiskDiagnosticTests(unittest.TestCase):
    def test_reports_daily_loss_limit_even_if_persisted_reason_is_emergency_stop(self):
        lines = build_paper_risk_diagnostic_lines(
            snapshot(cash=4.92), now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
        )
        joined = "\n".join(lines)
        self.assertIn("وضعیت عددی سقف زیان روزانه: ACTIVE", joined)
        self.assertIn("علت ثبت‌شده توقف موتور: EMERGENCY_STOP", joined)

    def test_marks_previous_utc_day_as_stale_without_claiming_current_daily_status(self):
        lines = build_paper_risk_diagnostic_lines(
            snapshot(cash=7.85488018, daily_start=7.93490906),
            now=datetime(2026, 11, 29, 8, 48, tzinfo=timezone.utc),
        )
        joined = "\n".join(lines)
        self.assertIn("وضعیت تاریخ مبنای روز UTC: STALE_SNAPSHOT", joined)
        self.assertIn("وضعیت عددی سقف زیان روزانه: STALE_SNAPSHOT", joined)
        self.assertIn("قفل زیان تجمعی درصدی: غیرفعال", joined)

    def test_current_utc_day_keeps_numeric_daily_status(self):
        lines = build_paper_risk_diagnostic_lines(
            snapshot(cash=4.92), now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
        )
        joined = "\n".join(lines)
        self.assertIn("وضعیت تاریخ مبنای روز UTC: CURRENT", joined)
        self.assertIn("وضعیت عددی سقف زیان روزانه: ACTIVE", joined)

    def test_lifetime_cumulative_drawdown_is_informational_not_a_lock(self):
        lines = build_paper_risk_diagnostic_lines(
            snapshot(cash=7.75), now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
        )
        joined = "\n".join(lines)
        self.assertIn("قفل زیان تجمعی درصدی: غیرفعال", joined)
        self.assertIn("حداکثر زیان هر معامله (USDT): 1.0000", joined)
        self.assertIn("سقف زیان روزانه (USDT): 3.0000", joined)

    def test_next_utc_reset_is_next_midnight(self):
        lines = build_paper_risk_diagnostic_lines(
            snapshot(cash=8.0),
            now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc),
        )
        self.assertIn(
            "بازنشانی بعدی روز UTC: 2026-11-29 00:00:00 UTC", "\n".join(lines)
        )

    def test_open_position_unrealized_loss_is_included_in_daily_limit(self):
        state = snapshot(cash=7.98, daily_start=8.0, capital=8.0)
        state["position"] = {
            "side": "BULLISH",
            "entry": 100.0,
            "last_price": 98.0,
            "quantity": 2.0,
        }
        lines = build_paper_risk_diagnostic_lines(
            state, now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
        )
        joined = "\n".join(lines)
        # Cash alone is above the daily floor; marked equity after adverse exit
        # slippage and fee is below it, matching PaperTradingEngine.equity.
        self.assertIn("وضعیت عددی سقف زیان روزانه: ACTIVE", joined)
        self.assertIn("قفل زیان تجمعی درصدی: غیرفعال", joined)
        self.assertIn("ارزش تخمینی حساب مجازی با هزینه خروج (USDT):", joined)
        self.assertIn("سود/زیان تحقق‌نیافته پس از هزینه خروج (USDT):", joined)

    def test_open_short_position_marks_adverse_exit_costs_conservatively(self):
        state = snapshot(cash=8.0, daily_start=8.0, capital=8.0)
        state["position"] = {
            "side": "BEARISH",
            "entry": 100.0,
            "last_price": 101.0,
            "quantity": 1.0,
        }
        lines = build_paper_risk_diagnostic_lines(
            state, now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
        )
        joined = "\n".join(lines)
        self.assertIn("سود/زیان تحقق‌نیافته پس از هزینه خروج (USDT): -", joined)

    def test_reports_open_position_symbol_protection_and_remaining_loss_headroom(self):
        state = snapshot(
            cash=7.77296194, daily_start=7.77587789, capital=8.0,
            daily_date="2026-12-02", daily_pct=1.0, max_pct=3.0,
        )
        state["position"] = {
            "symbol": "BNB_USDT",
            "side": "BULLISH",
            "entry": 570.0,
            "last_price": 569.95,
            "stop": 568.0,
            "target": 576.0,
            "quantity": 0.01,
        }
        lines = build_paper_risk_diagnostic_lines(
            state, now=datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        )
        joined = "\\n".join(lines)
        self.assertIn("نماد موقعیت آزمایشی باز: BNB_USDT", joined)
        self.assertIn("جهت موقعیت باز: خرید", joined)
        self.assertIn("حد ضرر موقعیت باز: 568", joined)
        self.assertIn("هدف قیمتی موقعیت باز: 576", joined)
        self.assertIn("حداکثر زیان هر معامله (USDT): 1.0000", joined)
        self.assertIn("فاصله ارزش حساب تا مرز توقف روزانه (USDT):", joined)

    def test_diagnostic_does_not_mutate_input_state(self):
        state = snapshot()
        before = dict(state)
        build_paper_risk_diagnostic_lines(
            state, now=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(state, before)

    def test_invalid_state_fails_read_only_without_crashing(self):
        self.assertTrue(
            build_paper_risk_diagnostic_lines({})[0].startswith(
                "وضعیت محاسبات ریسک آزمایشی: ERROR:"
            )
        )


if __name__ == "__main__":
    unittest.main()
