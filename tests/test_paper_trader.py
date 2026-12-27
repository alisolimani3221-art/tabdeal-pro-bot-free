import unittest
import time
from datetime import datetime, timedelta, timezone
from paper_trader import (PaperTradingEngine, rank_signal, diagnose_signal,
                          prepare_live_market_snapshot, PAPER_SCAN_INTERVAL_SECONDS,
                          paper_scan_due, reconcile_paper_market_tick,
                          summarize_closed_trades)
from paper_gap_policy import (
    effective_position_risk_gap, position_recovery_requires_flatten,
)


def setup(symbol="AAA_USDT", price=100.0, signal="BULLISH"):
    if signal == "BULLISH":
        return {"symbol": symbol, "price": price, "sma10": 99, "sma20": 98,
                "rsi14": 56, "atr14": 0.8, "signal": signal,
                "closed_candles": 23, "candle_open_time": 60_000,
                "zone_confirmed": True, "zone_type": "DEMAND",
                "zone_low": price - 0.6, "zone_high": price - 0.4,
                "zone_distance_atr": 0.5, "zone_pivot_open_time": 58_000,
                "zone_rejection": True,
                "timeframe_analysis": {"ready": True, "agreement": True,
                    "direction": "BULLISH", "entry_trigger": True, "15m_confirmation_ready": True,
                    "entry_trigger_direction": "BULLISH", "required_minutes": [1, 5, 15],
                    "closed_candles": {"1": 1439, "5": 288, "15": 96},
                    "signals": {"1": "BULLISH", "5": "BULLISH", "15": "BULLISH"},
                    "risk_range_by_timeframe": {"5": 0.8}}}
    return {"symbol": symbol, "price": price, "sma10": 101, "sma20": 102,
            "rsi14": 44, "atr14": 0.8, "signal": signal,
            "closed_candles": 23, "candle_open_time": 60_000,
            "zone_confirmed": True, "zone_type": "SUPPLY",
            "zone_low": price + 0.4, "zone_high": price + 0.6,
            "zone_distance_atr": 0.5, "zone_pivot_open_time": 58_000,
            "zone_rejection": True,
            "timeframe_analysis": {"ready": True, "agreement": True,
                "direction": "BEARISH", "entry_trigger": True, "15m_confirmation_ready": True,
                "entry_trigger_direction": "BEARISH", "required_minutes": [1, 5, 15],
                "closed_candles": {"1": 1439, "5": 288, "15": 96},
                "signals": {"1": "BEARISH", "5": "BEARISH", "15": "BEARISH"},
                "risk_range_by_timeframe": {"5": 0.8}}}


class PaperProcessRestartRecoveryTests(unittest.TestCase):
    def test_recent_persisted_position_survives_restart_until_live_protection_checks_it(self):
        original = PaperTradingEngine(capital=8)
        original.process_scan([setup()])
        self.assertIsNotNone(original.position)
        saved_position = dict(original.position)
        snapshot = original.export_state()

        # Simulate a quick Activity/process restart with a recent durable
        # checkpoint. No missing candle or stale-price evidence is present.
        restored = PaperTradingEngine.restore_state(snapshot)
        self.assertEqual(restored.position, saved_position)
        self.assertFalse(restored.halted)
        self.assertLessEqual(restored.persisted_state_age_seconds, 300.0)
        restored.set_entries_paused(True)

        must_flatten = position_recovery_requires_flatten(
            persisted_position=True,
            persisted_state_age_seconds=restored.persisted_state_age_seconds,
            risk_gap_detected=False,
        )
        risk_gap = effective_position_risk_gap(
            {"gap_detected": False, "risk_gap_detected": False},
            persisted_position_recovery=must_flatten,
        )
        self.assertFalse(risk_gap)
        event = restored.process_tick("AAA_USDT", 99.0)
        self.assertIsNone(event)
        self.assertIsNotNone(restored.position)
        self.assertFalse(restored.halted)

    def test_old_persisted_position_is_flattened_and_halted_fail_closed(self):
        original = PaperTradingEngine(capital=8)
        original.process_scan([setup()])
        snapshot = original.export_state()
        snapshot["state_saved_at_utc"] = (
            datetime.now(timezone.utc) - timedelta(seconds=600)
        ).isoformat().replace("+00:00", "Z")

        restored = PaperTradingEngine.restore_state(snapshot)
        self.assertGreater(restored.persisted_state_age_seconds, 300.0)
        must_flatten = position_recovery_requires_flatten(
            persisted_position=True,
            persisted_state_age_seconds=restored.persisted_state_age_seconds,
            risk_gap_detected=False,
        )
        self.assertTrue(must_flatten)
        risk_gap = effective_position_risk_gap(
            {"gap_detected": False, "risk_gap_detected": False},
            persisted_position_recovery=must_flatten,
        )
        self.assertTrue(risk_gap)
        event = restored.halt_for_data_gap("AAA_USDT", 99.0)
        self.assertIsNotNone(event)
        self.assertTrue(event["halted"])
        self.assertEqual(event["halt_reason"], "DATA_GAP")
        self.assertEqual(event["trade"]["reason"], "DATA_GAP")
        self.assertIsNone(restored.position)
        self.assertTrue(restored.halted)
        self.assertEqual(restored.closed_trades[-1]["symbol"], "AAA_USDT")

    def test_legacy_checkpoint_without_saved_time_is_not_treated_as_fresh(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        snapshot = engine.export_state()
        snapshot["schema_version"] = 5
        snapshot.pop("state_saved_at_utc")
        snapshot.pop("evaluation_audit")
        restored = PaperTradingEngine.restore_state(snapshot)
        self.assertIsNone(restored.persisted_state_age_seconds)
        self.assertTrue(position_recovery_requires_flatten(
            persisted_position=True,
            persisted_state_age_seconds=restored.persisted_state_age_seconds,
            risk_gap_detected=False,
        ))


class PaperTradeSummaryTests(unittest.TestCase):
    def test_summary_reports_last_ten_win_loss_fees_and_profit_factor(self):
        trades = []
        for index in range(12):
            trades.append({
                "side": "BULLISH" if index % 2 == 0 else "BEARISH",
                "net_pnl": 2.0 if index in (10, 11) else -1.0,
                "fees_entry": 0.1, "fees_exit": 0.1,
                "reason": "STOP" if index % 2 else "TARGET",
            })
        result = summarize_closed_trades(trades, limit=10)
        self.assertEqual(result["requested"], 10)
        self.assertEqual(result["valid"], 10)
        self.assertEqual(result["wins"], 2)
        self.assertEqual(result["losses"], 8)
        self.assertEqual(result["breakeven"], 0)
        self.assertAlmostEqual(result["win_rate_percent"], 20.0)
        self.assertAlmostEqual(result["net_pnl"], -4.0)
        self.assertAlmostEqual(result["average_win"], 2.0)
        self.assertAlmostEqual(result["average_loss"], -1.0)
        self.assertAlmostEqual(result["profit_factor"], 0.5)
        self.assertAlmostEqual(result["fees_total"], 2.0)
        self.assertEqual(result["reasons"], {"STOP": 5, "TARGET": 5})
        self.assertEqual(result["sides"]["BULLISH"]["count"], 5)
        self.assertEqual(result["sides"]["BEARISH"]["count"], 5)

    def test_summary_reports_holding_time_overall_and_by_exit_reason(self):
        result = summarize_closed_trades([
            {"net_pnl": -1.0, "reason": "STOP_TICK", "duration_seconds": 30},
            {"net_pnl": -2.0, "reason": "STOP_TICK", "duration_seconds": 90},
            {"net_pnl": -3.0, "reason": "DATA_GAP", "duration_seconds": 120},
            {"net_pnl": 1.0, "reason": "TARGET_TICK", "duration_seconds": None},
            {"net_pnl": 0.5, "reason": "OLD", "duration_seconds": "bad"},
            {"net_pnl": 0.2, "reason": "NEGATIVE", "duration_seconds": -1},
        ])
        self.assertEqual(result["holding_time"]["count"], 3)
        self.assertAlmostEqual(result["holding_time"]["average_seconds"], 80.0)
        self.assertAlmostEqual(result["holding_time"]["median_seconds"], 90.0)
        self.assertEqual(result["holding_time"]["min_seconds"], 30.0)
        self.assertEqual(result["holding_time"]["max_seconds"], 120.0)
        self.assertEqual(result["holding_time_by_reason"]["STOP_TICK"]["count"], 2)
        self.assertAlmostEqual(
            result["holding_time_by_reason"]["STOP_TICK"]["average_seconds"], 60.0
        )
        self.assertEqual(result["holding_time_by_reason"]["DATA_GAP"]["count"], 1)
        self.assertNotIn("TARGET_TICK", result["holding_time_by_reason"])

    def test_summary_skips_invalid_pnl_without_crashing(self):
        result = summarize_closed_trades([
            {"net_pnl": 1.0, "side": "BULLISH"},
            {"net_pnl": 0.5, "side": ["malformed"]},
            {"net_pnl": float("nan"), "side": "BEARISH"},
            {"net_pnl": "bad", "side": "BEARISH"},
            None,
        ])
        self.assertEqual(result["requested"], 4)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(result["wins"], 2)
        self.assertEqual(result["win_rate_percent"], 100.0)

    def test_summary_validates_history_and_limit(self):
        with self.assertRaises(ValueError):
            summarize_closed_trades({})
        for limit in (0, -1, 101, True, 1.5):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    summarize_closed_trades([], limit=limit)


class PaperTraderTests(unittest.TestCase):
    def test_data_gap_close_preserves_watchdog_exit_diagnostics(self):
        engine = PaperTradingEngine(capital=8.0)
        engine.position = {
            "symbol": "AAA_USDT", "side": "BULLISH", "entry": 100.0,
            "last_price": 100.0, "stop": 97.6, "target": 104.8,
            "quantity": 0.01, "fees_entry": 0.0005,
            "entry_time_utc": "2026-12-06T00:00:00Z",
            "max_favorable_price": 100.0, "max_adverse_price": 100.0,
        }
        engine.position["exit_source"] = "POSITION_MARKET_STALE_WATCHDOG"
        engine.position["last_trade_age_seconds_at_exit"] = 31.5

        result = engine.halt_for_data_gap("AAA_USDT", 99.5)

        self.assertTrue(result["halted"])
        self.assertEqual(result["trade"]["reason"], "DATA_GAP")
        self.assertEqual(
            result["trade"]["exit_source"], "POSITION_MARKET_STALE_WATCHDOG"
        )
        self.assertEqual(
            result["trade"]["last_trade_age_seconds_at_exit"], 31.5
        )
        self.assertTrue(engine.halted)
        self.assertIsNone(engine.position)

    def test_data_gap_risk_lock_does_not_change_halt_reason_or_allow_rearm(self):
        engine = PaperTradingEngine(capital=8.0, daily_loss_limit_usdt=3.0)
        engine.cash = 4.90
        engine.halted = True
        engine.halt_reason = "DATA_GAP"
        self.assertEqual(engine.data_gap_rearm_block_reason(), "DAILY_MAX_LOSS")
        self.assertTrue(engine.halted)
        self.assertEqual(engine.halt_reason, "DATA_GAP")
        with self.assertRaises(RuntimeError):
            engine.rearm_after_data_gap()

    def test_data_gap_recovery_is_allowed_when_risk_limits_are_clear(self):
        engine = PaperTradingEngine(capital=8.0)
        engine.halted = True
        engine.halt_reason = "DATA_GAP"
        self.assertIsNone(engine.data_gap_rearm_block_reason())
        result = engine.rearm_after_data_gap()
        self.assertTrue(result["rearmed"])
        self.assertFalse(engine.halted)

    def test_data_gap_risk_readiness_is_read_only_across_utc_rollover(self):
        from datetime import date
        engine = PaperTradingEngine(capital=8.0)
        engine.daily_loss_date = "2026-12-08"
        engine.daily_start_equity = 7.5
        engine.halted = True
        engine.halt_reason = "DATA_GAP"
        self.assertIsNone(engine.data_gap_rearm_block_reason(date(2026, 12, 9)))
        self.assertEqual(engine.daily_loss_date, "2026-12-08")
        self.assertEqual(engine.daily_start_equity, 7.5)
        result = engine.rearm_after_data_gap()
        self.assertTrue(result["rearmed"])
        self.assertEqual(engine.daily_loss_date, date.today().isoformat())
        self.assertEqual(engine.daily_start_equity, engine.cash)

    def test_data_gap_risk_readiness_rejects_utc_clock_rollback(self):
        from datetime import date
        engine = PaperTradingEngine(capital=8.0)
        engine.daily_loss_date = "2026-12-09"
        engine.halted = True
        engine.halt_reason = "DATA_GAP"
        self.assertEqual(
            engine.data_gap_rearm_block_reason(date(2026, 12, 8)),
            "UTC_CLOCK_INVALID",
        )
        from unittest.mock import patch
        with patch("paper_trader._utc_date_key", return_value="2026-12-08"):
            engine._refresh_daily_period()
            with self.assertRaisesRegex(RuntimeError, "UTC clock moved backwards"):
                engine.rearm_after_data_gap()
        self.assertEqual(engine.daily_loss_date, "2026-12-09")

    def test_paused_entries_block_new_position_openings(self):
        engine = PaperTradingEngine(capital=8.0)
        state = engine.set_entries_paused(True)
        self.assertTrue(state["entries_paused"])
        self.assertFalse(state["open_position_preserved"])
        result = engine.process_scan([setup()])
        self.assertEqual(result["events"], [])
        self.assertIsNone(result["open_position"])
        self.assertTrue(engine.entries_paused)

    def test_paused_entries_keep_existing_position_stop_management_active(self):
        engine = PaperTradingEngine(capital=8.0, fee_rate=0.0005, slippage_rate=0)
        opened = engine.process_scan([setup()])
        position = opened["open_position"]
        self.assertIsNotNone(position)
        engine.set_entries_paused(True)
        result = engine.process_tick("AAA_USDT", position["stop"] - 0.1)
        self.assertIsNotNone(result)
        self.assertEqual(result["event"], "CLOSED")
        self.assertEqual(result["trade"]["reason"], "STOP_TICK")
        self.assertIsNone(engine.position)
        self.assertTrue(engine.entries_paused)

    def test_paper_scan_scheduler_uses_five_second_interval(self):
        self.assertEqual(PAPER_SCAN_INTERVAL_SECONDS, 5.0)
        self.assertTrue(paper_scan_due(100.0, 0.0))
        self.assertFalse(paper_scan_due(104.999, 100.0))
        self.assertTrue(paper_scan_due(105.0, 100.0))
        self.assertFalse(paper_scan_due(104.0, 100.0))

    def test_paper_scan_scheduler_rejects_invalid_clock_values(self):
        for now, previous in ((True, 1), (float('nan'), 1), (1, float('inf')), (-1, 0)):
            with self.subTest(now=now, previous=previous):
                with self.assertRaises(ValueError):
                    paper_scan_due(now, previous)

    def test_live_snapshot_uses_current_trade_and_discards_pre_entry_candle_range(self):
        original = dict(setup(), candle_open=99.0, candle_high=110.0, candle_low=90.0)
        snapshot = prepare_live_market_snapshot(original, 102.5)
        self.assertEqual(snapshot["price"], 102.5)
        self.assertEqual(snapshot["candle_open"], 102.5)
        self.assertEqual(snapshot["candle_high"], 102.5)
        self.assertEqual(snapshot["candle_low"], 102.5)
        self.assertEqual(snapshot["sma20"], original["sma20"])
        self.assertEqual(snapshot["candle_open_time"], original["candle_open_time"])
        self.assertEqual(original["candle_high"], 110.0)

    def test_live_snapshot_preserves_closed_candle_price_for_signal_validation(self):
        original = dict(setup(), price=100.5, zone_low=99.9,
                         zone_high=100.1, zone_distance_atr=0.5)
        snapshot = prepare_live_market_snapshot(original, 98.5)
        self.assertEqual(snapshot["signal_price"], 100.5)
        self.assertEqual(snapshot["price"], 98.5)
        self.assertIsNotNone(rank_signal(snapshot))

    def test_live_price_cannot_create_a_signal_missing_from_closed_candle(self):
        original = dict(setup(), price=98.5)
        snapshot = prepare_live_market_snapshot(original, 100.5)
        self.assertIsNone(rank_signal(snapshot))

    def test_missing_five_minute_risk_range_does_not_block_one_minute_entry(self):
        candidate = setup()
        candidate.pop("timeframe_analysis", None)
        self.assertIsNotNone(rank_signal(candidate))

    def test_one_minute_atr_controls_protective_stop_distance(self):
        candidate = setup()
        candidate.pop("timeframe_analysis", None)
        candidate["atr14"] = 2.0
        candidate.update(zone_low=98.8, zone_high=99.0,
                         zone_distance_atr=0.5)
        engine = PaperTradingEngine()
        result = engine.process_scan([candidate])
        self.assertEqual(result["events"][0]["event"], "OPENED")
        position = result["open_position"]
        self.assertAlmostEqual(position["atr"], 2.0)
        self.assertAlmostEqual(position["entry"] - position["stop"], 6.0)
        self.assertAlmostEqual(position["target"] - position["entry"], 16.0)

    def test_one_minute_signal_requires_sma_trend_alignment(self):
        bullish_countertrend = dict(setup(), sma10=99.0, sma20=100.0)
        bearish_countertrend = setup(signal="BEARISH")
        bearish_countertrend["sma10"] = 102.0
        bearish_countertrend["sma20"] = 101.0
        self.assertIsNone(rank_signal(bullish_countertrend))
        self.assertIsNone(rank_signal(bearish_countertrend))
        self.assertIn("SMA10", diagnose_signal(bullish_countertrend))

    def test_paper_entry_requires_directional_zone_retest(self):
        valid = setup()
        self.assertIsNotNone(rank_signal(valid))
        for changes in (
            {"zone_confirmed": False},
            {"zone_rejection": False},
            {"zone_type": "SUPPLY"},
            {"zone_low": 100.0, "zone_high": 99.0},
            {"zone_distance_atr": 1.01},
            {"zone_pivot_open_time": None},
        ):
            candidate = dict(valid)
            candidate.update(changes)
            with self.subTest(changes=changes):
                self.assertIsNone(rank_signal(candidate))

        bearish = setup(signal="BEARISH")
        self.assertIsNotNone(rank_signal(bearish))
        self.assertIsNone(rank_signal(dict(bearish, zone_type="DEMAND")))

    def test_zone_rejection_is_explained_in_entry_diagnostics(self):
        candidate = dict(setup(), zone_confirmed=False)
        self.assertIn("ناحیه تقاضا", diagnose_signal(candidate))
        self.assertIn("ناحیه عرضه", diagnose_signal(
            dict(setup(signal="BEARISH"), zone_confirmed=False)
        ))

    def test_entry_is_skipped_when_fee_adjusted_target_is_only_cents(self):
        candidate = setup()
        candidate.pop("timeframe_analysis", None)
        candidate["atr14"] = 0.2
        engine = PaperTradingEngine()
        result = engine.process_scan([candidate])
        self.assertEqual(result["events"], [])
        self.assertIsNone(result["open_position"])
        self.assertEqual(engine.cash, engine.initial_capital)

    def test_early_five_minute_bias_does_not_block_one_minute_entry(self):
        candidate = setup()
        candidate["timeframe_analysis"]["closed_candles"]["15"] = 1
        candidate["timeframe_analysis"]["signals"]["15"] = "BEARISH"
        candidate["timeframe_analysis"]["15m_confirmation_ready"] = False
        self.assertIsNotNone(rank_signal(candidate))

    def test_fifteen_minute_bars_are_not_required_for_paper_entry(self):
        candidate = setup()
        candidate["timeframe_analysis"]["closed_candles"]["15"] = 0
        candidate["timeframe_analysis"]["signals"]["15"] = "BEARISH"
        candidate["timeframe_analysis"]["15m_confirmation_ready"] = False
        self.assertIsNotNone(rank_signal(candidate))

    def test_one_minute_neutral_label_does_not_override_five_and_fifteen_bias(self):
        candidate = setup()
        candidate["timeframe_analysis"]["signals"]["1"] = "NEUTRAL"
        candidate["signal"] = "BULLISH"
        self.assertIsNotNone(rank_signal(candidate))

    def test_diagnostics_describe_waiting_for_one_minute_trigger(self):
        candidate = dict(setup(), signal="NEUTRAL")
        candidate["timeframe_analysis"]["entry_trigger"] = False
        candidate["timeframe_analysis"]["entry_trigger_direction"] = None
        self.assertIn("یک‌دقیقه‌ای", diagnose_signal(candidate))

    def test_diagnostics_explain_fifteen_minute_confirmation_warmup(self):
        candidate = dict(setup(), signal="NEUTRAL")
        candidate["timeframe_analysis"]["closed_candles"]["15"] = 1
        candidate["timeframe_analysis"]["15m_confirmation_ready"] = False
        self.assertIn("یک‌دقیقه‌ای", diagnose_signal(candidate))

    def test_live_snapshot_rejects_invalid_current_trade_price(self):
        for value in (None, True, 0, -1, float("nan"), float("inf"), "bad"):
            with self.subTest(live_price=value):
                with self.assertRaises(ValueError):
                    prepare_live_market_snapshot(setup(), value)

    def test_entry_diagnostics_explain_neutral_and_invalid_setups(self):
        self.assertIn("جهت روشن ندارد", diagnose_signal(dict(setup(), signal="NEUTRAL")) )
        self.assertIn("RSI", diagnose_signal(dict(setup(), rsi14=75)))
        high_atr = dict(setup(), atr14=3.0, zone_distance_atr=0.1333333333333)
        self.assertIn("نوسان", diagnose_signal(high_atr))
        self.assertIn("تأیید شده", diagnose_signal(setup()))

    def test_rejects_signal_without_minimum_closed_candle_provenance(self):
        for value in (None, 0, 22, 22.9, True, "23"):
            with self.subTest(closed_candles=value):
                self.assertIsNone(rank_signal(dict(setup(), closed_candles=value)))

    def test_missing_or_conflicting_higher_timeframes_do_not_block_one_minute_entry(self):
        base = setup()
        for timeframe in (
            None,
            {"ready": False, "agreement": False, "direction": None, "signals": {}},
            {"ready": True, "agreement": False, "direction": None,
             "signals": {"1": "BULLISH", "5": "BULLISH", "15": "BEARISH"}},
            {"ready": True, "agreement": True, "direction": "BULLISH",
             "signals": {"1": "BULLISH", "5": "BEARISH", "15": "BEARISH"}},
        ):
            candidate = dict(base)
            candidate["timeframe_analysis"] = timeframe
            with self.subTest(timeframe=timeframe):
                self.assertIsNotNone(rank_signal(candidate))

    def test_diagnostics_do_not_require_higher_timeframe_metadata(self):
        candidate = dict(setup(), timeframe_analysis={
            "ready": False, "agreement": False, "direction": None, "signals": {}
        })
        self.assertIn("تأیید شده", diagnose_signal(candidate))

    def test_accepts_signal_with_minimum_closed_candle_provenance(self):
        self.assertIsNotNone(rank_signal(setup()))
        self.assertIsNotNone(rank_signal(dict(setup(), closed_candles=24)))

    def test_diagnostics_keep_entry_blocked_below_23_closed_candles(self):
        self.assertIn("۲۳", diagnose_signal(dict(setup(), closed_candles=22)))

    def test_rejects_signal_without_valid_closed_candle_timestamp(self):
        for value in (None, 0, -1, True, "60000"):
            with self.subTest(candle_open_time=value):
                self.assertIsNone(rank_signal(dict(setup(), candle_open_time=value)))

    def test_rejects_neutral_or_extreme_volatility(self):
        self.assertIsNone(rank_signal(dict(setup(), signal="NEUTRAL")))
        self.assertIsNone(rank_signal(dict(setup(), atr14=3.0)))

    def test_opens_only_paper_position_with_eight_dollar_capital(self):
        engine = PaperTradingEngine(capital=8)
        result = engine.process_scan([setup()])
        self.assertEqual(result["events"][0]["event"], "OPENED")
        self.assertEqual(result["open_position"]["symbol"], "AAA_USDT")
        self.assertLessEqual(result["open_position"]["notional"] /
                             result["open_position"]["leverage"], 2.0)
        self.assertLessEqual(result["open_position"]["risk_budget"], 1.0)

    def test_tick_exit_records_trigger_price_fill_price_reason_and_duration(self):
        engine = PaperTradingEngine(
            capital=8, fee_rate=0.0005, slippage_rate=0.001
        )
        opened = engine.process_scan([setup()])
        position = opened["open_position"]
        self.assertTrue(position["entry_time_utc"].endswith("Z"))
        trigger_price = position["stop"] - 0.1
        closed = engine.process_tick("AAA_USDT", trigger_price)
        trade = closed["trade"]
        self.assertEqual(trade["reason"], "STOP_TICK")
        self.assertAlmostEqual(trade["exit_trigger_price"], trigger_price)
        self.assertAlmostEqual(
            trade["exit"], trigger_price * (1 - engine.slippage_rate)
        )
        self.assertTrue(trade["closed_at_utc"].endswith("Z"))
        self.assertIsNotNone(trade["duration_seconds"])
        self.assertGreaterEqual(trade["duration_seconds"], 0)
        self.assertAlmostEqual(
            trade["entry"] - trade["stop"], 3.0 * trade["atr"]
        )
        self.assertAlmostEqual(
            trade["initial_stop_distance"], trade["entry"] - trade["stop"]
        )
        self.assertGreaterEqual(trade["mae_percent"], 0.0)
        self.assertGreaterEqual(trade["mfe_percent"], 0.0)
        self.assertEqual(trade["max_adverse_price"], trigger_price)

    def test_legacy_open_position_without_entry_timestamp_still_restores(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        state = engine.export_state()
        state["position"].pop("entry_time_utc")
        restored = PaperTradingEngine.restore_state(state)
        self.assertIsNone(restored.position["entry_time_utc"])
        closed = restored.process_tick(
            "AAA_USDT", restored.position["stop"] - 0.1
        )
        self.assertIsNone(closed["trade"]["duration_seconds"])

    def test_restore_rejects_invalid_entry_timestamp(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        state = engine.export_state()
        state["position"]["entry_time_utc"] = "2026-11-26T10:00:00"
        with self.assertRaises(ValueError):
            PaperTradingEngine.restore_state(state)

    def test_stop_closes_position_and_records_net_result(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        result = engine.process_scan([dict(setup(price=97.5), signal="NEUTRAL")])
        self.assertTrue(any(e["event"] == "CLOSED" for e in result["events"]))
        self.assertIsNone(result["open_position"])
        self.assertEqual(engine.closed_trades[-1]["reason"], "STOP")
        self.assertAlmostEqual(engine.closed_trades[-1]["net_pnl"],
                               engine.closed_trades[-1]["gross_pnl"]
                               - engine.closed_trades[-1]["fees_entry"]
                               - engine.closed_trades[-1]["fees_exit"])

    def test_cash_matches_round_trip_net_pnl_after_close(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        trigger_price = engine.position["stop"] - 0.1
        result = engine.process_tick("AAA_USDT", trigger_price)
        trade = result["trade"]

        # Cash already paid the entry fee at open. After close it must reconcile
        # exactly to initial capital plus the complete round-trip net PnL.
        self.assertAlmostEqual(engine.cash, 8.0 + trade["net_pnl"])
        self.assertAlmostEqual(
            trade["net_pnl"],
            trade["gross_pnl"] - trade["fees_entry"] - trade["fees_exit"],
        )

    def test_one_minute_noise_inside_wider_atr_stop_does_not_close_position(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        # A 1.5 ATR adverse move would have hit the old stop; the 3 ATR
        # bracket keeps the position open while retaining the same cash-risk cap.
        result = engine.process_scan([dict(setup(price=98.7), signal="NEUTRAL")])
        self.assertEqual(result["events"], [])
        self.assertIsNotNone(result["open_position"])
        self.assertAlmostEqual(
            engine.position["entry"] - engine.position["stop"],
            3.0 * engine.position["atr"],
        )

    def test_target_activates_long_trailing_protection_instead_of_closing(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        result = engine.process_scan([dict(setup(price=107.0), signal="NEUTRAL")])
        self.assertEqual(result["events"], [])
        self.assertIsNotNone(engine.position)
        self.assertTrue(engine.position["trailing_active"])
        self.assertGreater(engine.position["stop"], engine.position["entry"])
        self.assertGreater(engine.position["best_price"], engine.position["target"])

    def test_long_stop_triggers_on_intrabar_low_even_when_close_recovers(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        candle = dict(setup(price=100.5), signal="NEUTRAL",
                      candle_open=100.5, candle_high=101.0, candle_low=97.0)
        result = engine.process_scan([candle])
        self.assertEqual(result["events"][0]["trade"]["reason"], "STOP")
        self.assertAlmostEqual(result["events"][0]["trade"]["exit"],
                               result["events"][0]["trade"]["stop"])

    def test_stop_wins_when_stop_and_target_are_both_touched(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        candle = dict(setup(price=100.5), signal="NEUTRAL",
                      candle_open=100.5, candle_high=106.0, candle_low=97.0)
        result = engine.process_scan([candle])
        self.assertEqual(result["events"][0]["trade"]["reason"], "STOP")

    def test_short_stop_triggers_on_intrabar_high(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup(signal="BEARISH")])
        candle = dict(setup(price=100.5, signal="BEARISH"), signal="NEUTRAL",
                      candle_open=100.5, candle_high=103.0, candle_low=99.0)
        result = engine.process_scan([candle])
        self.assertEqual(result["events"][0]["trade"]["reason"], "STOP")

    def test_stop_closes_short_position(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup(signal="BEARISH")])
        result = engine.process_scan([dict(setup(price=103.0, signal="BEARISH"),
                                           signal="NEUTRAL")])
        self.assertEqual(result["events"][0]["trade"]["reason"], "STOP")

    def test_target_activates_short_trailing_protection_instead_of_closing(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup(signal="BEARISH")])
        result = engine.process_scan([dict(setup(price=93.0, signal="BEARISH"),
                                           signal="NEUTRAL")])
        self.assertEqual(result["events"], [])
        self.assertIsNotNone(engine.position)
        self.assertTrue(engine.position["trailing_active"])
        self.assertLess(engine.position["stop"], engine.position["entry"])
        self.assertLess(engine.position["best_price"], engine.position["target"])

    def test_does_not_reopen_on_same_candle_after_stop_across_scans(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        result = engine.process_scan([setup(price=97.5)])
        self.assertTrue(any(e["event"] == "CLOSED" for e in result["events"]))
        self.assertFalse(any(e["event"] == "OPENED" for e in result["events"]))
        self.assertIsNone(result["open_position"])
        repeated = engine.process_scan([setup(price=100.0)])
        self.assertFalse(any(e["event"] == "OPENED" for e in repeated["events"]))
        self.assertIsNone(repeated["open_position"])

    def test_allows_entry_on_a_new_candle_after_previous_candle_entry(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        engine.process_scan([setup(price=97.5)])
        result = engine.process_scan([dict(setup(), candle_open_time=120_000)])
        self.assertTrue(any(e["event"] == "OPENED" for e in result["events"]))

    def test_last_entry_candle_survives_engine_restore(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        restored = PaperTradingEngine.restore_state(engine.export_state())
        self.assertEqual(restored.last_entry_candle,
                         {"symbol": "AAA_USDT", "open_time": 60_000})
        repeated = restored.process_scan([setup()])
        self.assertFalse(any(e["event"] == "OPENED" for e in repeated["events"]))

    def test_entry_fee_does_not_consume_required_margin(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.01, slippage_rate=0)
        result = engine.process_scan([setup()])
        if result["open_position"]:
            self.assertLessEqual(result["open_position"]["notional"] /
                                 result["open_position"]["leverage"],
                                 result["cash"])

    def test_rejects_volatility_above_two_percent(self):
        self.assertIsNone(rank_signal(dict(setup(), atr14=2.1)))

    def test_rejects_non_usdt_symbol(self):
        self.assertIsNone(rank_signal(setup(symbol="BTC_BTC")))

    def test_rejects_malformed_and_empty_symbols(self):
        for symbol in ("", "USDT", "AAA-USDT", "AAA/USDT", "_USDT", "AAA__USDT", "A_AAA_USDT", "AAA USDT"):
            with self.subTest(symbol=symbol):
                self.assertIsNone(rank_signal(setup(symbol=symbol)))

    def test_rejects_non_list_scan_input_safely(self):
        engine = PaperTradingEngine(capital=8)
        result = engine.process_scan(None)
        self.assertEqual(result["events"], [])
        self.assertIsNone(result["open_position"])

    def test_rejects_fractional_max_leverage(self):
        with self.assertRaises(ValueError):
            PaperTradingEngine(capital=8, max_leverage=2.5)

    def test_rejects_candidate_without_symbol(self):
        candidate = setup()
        candidate.pop("symbol")
        self.assertIsNone(rank_signal(candidate))

    def test_one_position_at_a_time(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        result = engine.process_scan([setup("BBB_USDT"), setup("CCC_USDT")])
        self.assertEqual(result["open_position"]["symbol"], "AAA_USDT")

    def test_risk_and_leverage_caps_are_enforced(self):
        with self.assertRaises(ValueError):
            PaperTradingEngine(capital=8, risk_percent=1)
        with self.assertRaises(ValueError):
            PaperTradingEngine(capital=8, max_leverage=5)

    def test_rejects_invalid_capital_and_risk_parameters(self):
        for kwargs in ({"capital": 0}, {"capital": True}, {"risk_percent": 0},
                       {"risk_percent": float("nan")}, {"fee_rate": 0},
                       {"fee_rate": 0.06}, {"slippage_rate": -0.1},
                       {"slippage_rate": 0.02}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises((ValueError, TypeError)):
                    PaperTradingEngine(**kwargs)

    def test_rejects_boolean_and_nonfinite_candidate_values(self):
        for field, value in (("price", True), ("sma10", float("inf")),
                             ("sma20", float("nan")), ("atr14", False),
                             ("rsi14", True), ("rsi14", float("inf"))):
            with self.subTest(field=field, value=value):
                self.assertIsNone(rank_signal(dict(setup(), **{field: value})))

    def test_rejects_missing_technical_fields(self):
        for field in ("price", "sma10", "sma20", "rsi14", "atr14"):
            candidate = setup()
            candidate.pop(field)
            with self.subTest(field=field):
                self.assertIsNone(rank_signal(candidate))

    def test_candidate_ordering_prefers_higher_score(self):
        engine = PaperTradingEngine(capital=8)
        result = engine.process_scan([setup("AAA_USDT"), setup("BBB_USDT", price=100)])
        self.assertTrue(result["candidates"])
        self.assertEqual(result["open_position"]["symbol"],
                         result["candidates"][0]["symbol"])


    def test_emergency_stop_closes_open_paper_position_at_last_mark(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        last_mark = engine.position["last_price"]
        result = engine.emergency_close()
        self.assertEqual(result["event"], "CLOSED")
        self.assertEqual(result["trade"]["reason"], "EMERGENCY_STOP")
        self.assertEqual(result["trade"]["exit"], last_mark)
        self.assertIsNone(engine.position)
        self.assertAlmostEqual(
            result["trade"]["net_pnl"],
            result["trade"]["gross_pnl"] - result["trade"]["fees_entry"] - result["trade"]["fees_exit"]
        )

    def test_internal_emergency_close_preserves_specific_exit_source(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])

        result = engine.emergency_close(
            "shared market stream queue overflow",
            exit_source="SHARED_STREAM_QUEUE_OVERFLOW",
        )

        self.assertEqual(result["event"], "CLOSED")
        self.assertEqual(result["trade"]["reason"], "EMERGENCY_STOP")
        self.assertEqual(
            result["trade"]["exit_source"], "SHARED_STREAM_QUEUE_OVERFLOW"
        )
        self.assertTrue(engine.halted)
        self.assertIsNone(engine.position)

    def test_emergency_stop_with_no_position_is_idempotent(self):
        engine = PaperTradingEngine(capital=8)
        self.assertEqual(engine.emergency_close(), {"event": "STOPPED", "trade": None})
        self.assertEqual(engine.emergency_close(), {"event": "STOPPED", "trade": None})

    def test_exact_internal_shared_stream_exit_migrates_to_data_gap(self):
        engine = PaperTradingEngine(capital=8)
        engine.emergency_close("shared market WebSocket worker exited; position data unavailable")
        restored = PaperTradingEngine.restore_state(engine.export_state())
        self.assertTrue(restored.reclassify_internal_shared_stream_exit_as_data_gap())
        self.assertTrue(restored.halted)
        self.assertEqual(restored.halt_reason, "DATA_GAP")
        self.assertIsNone(restored.position)
        self.assertIn("fresh contiguous", restored.halt_detail)
        # Reclassification is not re-arming; history and risk gates still apply.
        with self.assertRaises(RuntimeError):
            restored.rearm_after_operator_stop()

    def test_internal_stream_migration_never_clears_manual_or_other_halts(self):
        for detail in ("operator requested emergency stop", "periodic scan failure: RuntimeError",
                       "shared market WebSocket worker exited; position data unavailable (timeout)"):
            engine = PaperTradingEngine(capital=8)
            engine.emergency_close(detail)
            self.assertFalse(engine.reclassify_internal_shared_stream_exit_as_data_gap())
            self.assertEqual(engine.halt_reason, "EMERGENCY_STOP")
        engine = PaperTradingEngine(capital=8)
        engine.halted = True
        engine.halt_reason = "EMERGENCY_STOP"
        engine.halt_detail = "shared market WebSocket worker exited; position data unavailable"
        engine.position = {"symbol": "BTC_USDT"}
        self.assertFalse(engine.reclassify_internal_shared_stream_exit_as_data_gap())
        self.assertEqual(engine.halt_reason, "EMERGENCY_STOP")

    def test_emergency_stop_detail_survives_restart_and_clears_on_rearm(self):
        engine = PaperTradingEngine(capital=8)
        engine.emergency_close("periodic scan failure: RuntimeError")
        saved = engine.export_state()
        self.assertEqual(saved["schema_version"], 7)
        restored = PaperTradingEngine.restore_state(saved)
        self.assertEqual(
            restored.halt_detail, "periodic scan failure: RuntimeError"
        )
        restored.rearm_after_operator_stop()
        self.assertIsNone(restored.halt_detail)
        self.assertFalse(restored.halted)

    def test_schema_v7_checkpoint_timestamp_and_audit_are_validated_and_restored(self):
        engine = PaperTradingEngine(capital=8)
        saved = engine.export_state()
        self.assertEqual(saved["schema_version"], 7)
        self.assertIsNotNone(saved["state_saved_at_utc"])
        restored = PaperTradingEngine.restore_state(saved)
        self.assertIsNotNone(restored.persisted_state_age_seconds)
        self.assertGreaterEqual(restored.persisted_state_age_seconds, 0)
        self.assertLess(restored.persisted_state_age_seconds, 5)

    def test_disk_writes_do_not_refresh_market_checkpoint_but_live_ticks_do(self):
        engine = PaperTradingEngine(capital=8)
        opened = engine.process_scan([setup(symbol="BTC_USDT")])
        self.assertIsNotNone(opened["open_position"])
        restored = PaperTradingEngine.restore_state(engine.export_state())
        checkpoint = restored.export_state()["state_saved_at_utc"]

        # Startup/UI persistence and mode toggles must not disguise an old
        # position as recently observed by the market.
        restored.set_entries_paused(True)
        self.assertEqual(restored.export_state()["state_saved_at_utc"], checkpoint)

        time.sleep(0.02)
        restored.process_tick("BTC_USDT", 100.1)
        self.assertNotEqual(restored.export_state()["state_saved_at_utc"], checkpoint)

    def test_schema_v5_and_legacy_checkpoints_have_unknown_age(self):
        current = PaperTradingEngine(capital=8).export_state()
        legacy = dict(current)
        legacy["schema_version"] = 5
        legacy.pop("state_saved_at_utc")
        legacy.pop("evaluation_audit")
        restored = PaperTradingEngine.restore_state(legacy)
        self.assertIsNone(restored.persisted_state_age_seconds)
        # Re-exporting the upgraded legacy state must not invent a fresh market
        # checkpoint and accidentally permit an old open position to survive.
        migrated = restored.export_state()
        self.assertIsNone(migrated["state_saved_at_utc"])
        restored_again = PaperTradingEngine.restore_state(migrated)
        self.assertIsNone(restored_again.persisted_state_age_seconds)

    def test_schema_v7_rejects_missing_or_invalid_checkpoint_timestamp(self):
        current = PaperTradingEngine(capital=8).export_state()
        missing = dict(current)
        missing.pop("state_saved_at_utc")
        with self.assertRaises(ValueError):
            PaperTradingEngine.restore_state(missing)
        for value in ("", "2026-12-15T12:00:00", "not-a-time"):
            with self.subTest(value=value):
                invalid = dict(current)
                invalid["state_saved_at_utc"] = value
                with self.assertRaises(ValueError):
                    PaperTradingEngine.restore_state(invalid)

    def test_restore_remains_compatible_with_schema_v1_and_v2(self):
        engine = PaperTradingEngine(capital=8)
        current = engine.export_state()
        version_two = dict(current)
        version_two["schema_version"] = 2
        version_two.pop("state_saved_at_utc")
        version_two.pop("evaluation_audit")
        version_two.pop("halt_detail")
        version_two.pop("daily_loss_percent")
        version_two.pop("daily_loss_date")
        version_two.pop("daily_start_equity")
        version_two.pop("max_trade_loss_usdt")
        version_two.pop("daily_loss_limit_usdt")
        restored_two = PaperTradingEngine.restore_state(version_two)
        self.assertIsNone(restored_two.halt_detail)

        version_one = dict(version_two)
        version_one["schema_version"] = 1
        version_one.pop("last_entry_candle")
        restored_one = PaperTradingEngine.restore_state(version_one)
        self.assertIsNone(restored_one.halt_detail)

        version_three = dict(current)
        version_three["schema_version"] = 3
        version_three.pop("state_saved_at_utc")
        version_three.pop("evaluation_audit")
        version_three.pop("daily_loss_percent")
        version_three.pop("daily_loss_date")
        version_three.pop("daily_start_equity")
        version_three.pop("max_trade_loss_usdt")
        version_three.pop("daily_loss_limit_usdt")
        restored_three = PaperTradingEngine.restore_state(version_three)
        self.assertEqual(restored_three.daily_loss_percent, 1.0)

        # Legacy halted files must migrate without losing their original reason
        # or becoming unrestorable on the next launch.
        for legacy in (version_one, version_two, version_three):
            legacy_halted = dict(legacy)
            legacy_halted["halted"] = True
            legacy_halted["halt_reason"] = "EMERGENCY_STOP"
            if legacy_halted["schema_version"] == 3:
                legacy_halted["halt_detail"] = "legacy schema v3 stop: EMERGENCY_STOP"
            migrated = PaperTradingEngine.restore_state(legacy_halted)
            self.assertIn("EMERGENCY_STOP", migrated.halt_detail)
            upgraded_snapshot = migrated.export_state()
            self.assertEqual(upgraded_snapshot["schema_version"], 7)
            restored_again = PaperTradingEngine.restore_state(upgraded_snapshot)
            self.assertEqual(restored_again.halt_reason, "EMERGENCY_STOP")
            self.assertIn("EMERGENCY_STOP", restored_again.halt_detail)


    def test_emergency_stop_permanently_blocks_later_entries(self):
        engine = PaperTradingEngine(capital=8)
        engine.emergency_close()
        result = engine.process_scan([setup()])
        self.assertTrue(result["halted"])
        self.assertIsNone(result["open_position"])
        self.assertEqual(result["events"], [])
    def test_operator_stop_rearm_preserves_paper_history_and_cash(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        engine.emergency_close()
        previous_cash = engine.cash
        previous_trades = [dict(item) for item in engine.closed_trades]
        previous_scans = engine.scans
        result = engine.rearm_after_operator_stop()
        self.assertEqual(result, {
            "halted": False, "rearmed": True, "live_order_submitted": False
        })
        self.assertFalse(engine.halted)
        self.assertIsNone(engine.halt_reason)
        self.assertIsNone(engine.position)
        self.assertEqual(engine.cash, previous_cash)
        self.assertEqual(engine.closed_trades, previous_trades)
        self.assertEqual(engine.scans, previous_scans)
        restored = PaperTradingEngine.restore_state(engine.export_state())
        self.assertFalse(restored.halted)
        self.assertEqual(restored.closed_trades, previous_trades)

    def test_paper_engine_rearm_rejects_max_loss_and_open_position(self):
        engine = PaperTradingEngine(capital=8)
        engine.halted = True
        engine.halt_reason = "MAX_LOSS"
        with self.assertRaisesRegex(RuntimeError, "only an explicit operator"):
            engine.rearm_after_operator_stop()
        engine.halt_reason = "EMERGENCY_STOP"
        engine.position = {"symbol": "AAA_USDT"}
        with self.assertRaisesRegex(RuntimeError, "open paper position"):
            engine.rearm_after_operator_stop()
        daily_limited = PaperTradingEngine(capital=8, daily_loss_limit_usdt=3.0)
        daily_limited.halted = True
        daily_limited.halt_reason = "EMERGENCY_STOP"
        daily_limited.cash = 4.9
        daily_limited.daily_start_equity = 8.0
        with self.assertRaisesRegex(RuntimeError, "maximum UTC daily paper loss"):
            daily_limited.rearm_after_operator_stop()
        self.assertTrue(daily_limited.halted)
        self.assertEqual(daily_limited.halt_reason, "DAILY_MAX_LOSS")
        self.assertIn("daily", daily_limited.halt_detail.lower())


    def test_engine_never_exposes_live_order_method(self):
        engine = PaperTradingEngine(capital=8)
        self.assertFalse(hasattr(engine, "create_order"))
        self.assertFalse(hasattr(engine, "new_order"))



    def test_old_lifetime_percentage_loss_does_not_halt_engine(self):
        engine = PaperTradingEngine(
            capital=8, risk_percent=0.5, max_loss_percent=0.1,
            fee_rate=0.0005, slippage_rate=0,
        )
        engine.process_scan([setup()])
        engine.cash = 7.991
        result = engine.process_scan([
            dict(setup(price=97.5), signal="NEUTRAL")
        ])
        self.assertFalse(result["halted"])
        self.assertIsNone(result["halt_reason"])
        self.assertEqual(result["events"][-1]["trade"]["reason"], "STOP")

    def test_state_round_trip_preserves_open_position_and_negative_closed_pnl(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        restored = PaperTradingEngine.restore_state(engine.export_state())
        self.assertEqual(restored.position, engine.position)
        self.assertAlmostEqual(restored.cash, engine.cash)

        closed = restored.process_scan([
            dict(setup(price=97.5), signal="NEUTRAL")
        ])
        self.assertEqual(closed["events"][0]["trade"]["reason"], "STOP")
        self.assertLess(closed["events"][0]["trade"]["net_pnl"], 0)
        recovered = PaperTradingEngine.restore_state(restored.export_state())
        self.assertIsNone(recovered.position)
        self.assertEqual(len(recovered.closed_trades), 1)
        self.assertLess(recovered.closed_trades[0]["net_pnl"], 0)

    def test_restore_rejects_corrupt_or_inconsistent_state(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        valid = engine.export_state()
        invalid_states = []
        bad = dict(valid)
        bad["schema_version"] = True
        invalid_states.append(bad)
        bad = dict(valid)
        bad["cash"] = float("inf")
        invalid_states.append(bad)
        bad = dict(valid)
        bad["halted"] = True
        bad["halt_reason"] = "unexpected halt"
        invalid_states.append(bad)
        for state in invalid_states:
            with self.subTest(state=state), self.assertRaises(ValueError):
                PaperTradingEngine.restore_state(state)

    def test_max_loss_setting_rejects_boolean_and_out_of_range_values(self):
        for value in (True, False, 0, float("nan"), 25.1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PaperTradingEngine(capital=8, max_loss_percent=value)


    def test_daily_loss_cap_is_one_percent_and_closes_open_position_on_tick(self):
        engine = PaperTradingEngine(capital=8, daily_loss_percent=1.0)
        engine.process_scan([setup()], now="2026-11-24")
        self.assertIsNotNone(engine.position)
        # A profitable prior-day close can make today's starting equity exceed
        # current equity; a modest live drawdown must then trip today's 1% cap.
        engine.daily_start_equity = 20.0
        result = engine.process_tick("AAA_USDT", 99.5, now="2026-11-24")
        self.assertTrue(result["halted"])
        self.assertEqual(result["halt_reason"], "DAILY_MAX_LOSS")
        self.assertEqual(result["trade"]["reason"], "DAILY_MAX_LOSS")
        self.assertIsNone(engine.position)
        restored = PaperTradingEngine.restore_state(engine.export_state())
        self.assertTrue(restored.halted)
        self.assertEqual(restored.halt_reason, "DAILY_MAX_LOSS")
        self.assertEqual(restored.daily_loss_date, "2026-11-24")
        self.assertEqual(restored.daily_start_equity, 20.0)

    def test_daily_loss_cap_is_checked_during_scan_marking(self):
        engine = PaperTradingEngine(capital=8, daily_loss_percent=1.0)
        engine.process_scan([setup()], now="2026-11-24")
        engine.daily_start_equity = 20.0
        result = engine.process_scan(
            [dict(setup(price=99.5), signal="NEUTRAL")],
            now="2026-11-24",
        )
        self.assertTrue(result["halted"])
        self.assertEqual(result["halt_reason"], "DAILY_MAX_LOSS")
        self.assertEqual(result["events"][-1]["trade"]["reason"], "DAILY_MAX_LOSS")
        self.assertIsNone(engine.position)

    def test_daily_period_rolls_at_utc_midnight_without_carrying_old_drawdown(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()], now="2026-11-23")
        engine.daily_loss_date = "2026-11-23"
        engine.daily_start_equity = 20.0
        result = engine.process_tick("AAA_USDT", 100.1, now="2026-11-24")
        self.assertIsNone(result)
        self.assertEqual(engine.daily_loss_date, "2026-11-24")
        self.assertAlmostEqual(engine.daily_start_equity, engine.equity)
        self.assertFalse(engine.halted)

    def test_daily_loss_halt_cannot_rearm_before_next_utc_day(self):
        engine = PaperTradingEngine(capital=8, daily_loss_percent=1.0)
        engine.halted = True
        engine.halt_reason = "DAILY_MAX_LOSS"
        engine.halt_detail = "UTC daily paper loss limit reached"
        engine.daily_loss_date = "2026-11-24"
        engine.daily_start_equity = 8.0
        engine.cash = 7.9

        self.assertFalse(engine.daily_reset_available(now="2026-11-24"))
        with self.assertRaisesRegex(RuntimeError, "next UTC day"):
            engine.rearm_after_daily_reset(now="2026-11-24")
        self.assertTrue(engine.halted)
        self.assertEqual(engine.halt_reason, "DAILY_MAX_LOSS")

    def test_daily_loss_halt_rearms_after_utc_day_with_new_baseline(self):
        engine = PaperTradingEngine(capital=8, daily_loss_percent=1.0)
        engine.halted = True
        engine.halt_reason = "DAILY_MAX_LOSS"
        engine.halt_detail = "UTC daily paper loss limit reached"
        engine.daily_loss_date = "2026-11-24"
        engine.daily_start_equity = 8.0
        engine.cash = 7.9

        self.assertTrue(engine.daily_reset_available(now="2026-11-25"))
        result = engine.rearm_after_daily_reset(now="2026-11-25")
        self.assertTrue(result["rearmed"])
        self.assertTrue(result["daily_period_reset"])
        self.assertFalse(engine.halted)
        self.assertIsNone(engine.halt_reason)
        self.assertEqual(engine.daily_loss_date, "2026-11-25")
        self.assertAlmostEqual(engine.daily_start_equity, 7.9)
        self.assertEqual(engine.cash, 7.9)

    def test_daily_reset_releases_old_lifetime_drawdown_lock(self):
        engine = PaperTradingEngine(capital=8, max_loss_percent=3.0)
        engine.halted = True
        engine.halt_reason = "DAILY_MAX_LOSS"
        engine.halt_detail = "legacy daily halt"
        engine.daily_loss_date = "2026-11-24"
        engine.daily_start_equity = 8.0
        engine.cash = 7.7

        result = engine.rearm_after_daily_reset(now="2026-11-25")
        self.assertTrue(result["rearmed"])
        self.assertFalse(engine.halted)
        self.assertIsNone(engine.halt_reason)
        self.assertEqual(engine.daily_loss_date, "2026-11-25")

    def test_daily_reset_rearm_rejects_open_position_and_wrong_halt_reason(self):
        engine = PaperTradingEngine(capital=8)
        engine.halted = True
        engine.halt_reason = "DAILY_MAX_LOSS"
        engine.position = {"symbol": "AAA_USDT"}
        with self.assertRaisesRegex(RuntimeError, "open paper position"):
            engine.rearm_after_daily_reset(now="2026-11-25")
        engine.position = None
        engine.halt_reason = "DATA_GAP"
        with self.assertRaisesRegex(RuntimeError, "only a daily-loss halt"):
            engine.rearm_after_daily_reset(now="2026-11-25")

    def test_daily_loss_limit_rejects_values_above_one_percent(self):
        for value in (True, False, 0, float("nan"), 1.01, 2):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PaperTradingEngine(capital=8, daily_loss_percent=value)

    def test_tick_checks_fixed_daily_loss_before_stop_is_hit(self):
        engine = PaperTradingEngine(capital=8, daily_loss_limit_usdt=3.0)
        engine.process_scan([setup()])
        engine.daily_start_equity = 11.0
        result = engine.process_tick("AAA_USDT", 99.5, now=engine.daily_loss_date)
        self.assertTrue(result["halted"])
        self.assertEqual(result["halt_reason"], "DAILY_MAX_LOSS")
        self.assertEqual(result["trade"]["reason"], "DAILY_MAX_LOSS")
        self.assertIsNone(engine.position)

    def test_reconnect_tick_reconciler_flattens_open_position_on_gap(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        result = reconcile_paper_market_tick(
            engine, "AAA_USDT", 99.5, gap_detected=True,
            now=engine.daily_loss_date,
        )
        self.assertTrue(result["halted"])
        self.assertEqual(result["halt_reason"], "DATA_GAP")
        self.assertEqual(result["trade"]["reason"], "DATA_GAP")
        self.assertIsNone(engine.position)

    def test_restored_open_position_is_flattened_on_first_recovery_tick(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        recovered = PaperTradingEngine.restore_state(engine.export_state())
        self.assertIsNotNone(recovered.position)

        # A restarted process has no candle history for its offline interval.
        # Its first fresh tick must be treated as a data gap.
        result = reconcile_paper_market_tick(
            recovered, "AAA_USDT", 99.5, gap_detected=True,
            now=recovered.daily_loss_date,
        )
        self.assertTrue(result["halted"])
        self.assertEqual(result["halt_reason"], "DATA_GAP")
        self.assertEqual(result["trade"]["reason"], "DATA_GAP")
        self.assertIsNone(recovered.position)
        self.assertEqual(recovered.closed_trades[-1]["reason"], "DATA_GAP")

    def test_gap_without_open_position_does_not_create_a_halt(self):
        engine = PaperTradingEngine(capital=8)
        result = reconcile_paper_market_tick(
            engine, "AAA_USDT", 100, gap_detected=True,
            now=engine.daily_loss_date,
        )
        self.assertIsNone(result)
        self.assertFalse(engine.halted)
        self.assertIsNone(engine.position)

    def test_operator_rearm_cannot_bypass_active_daily_loss_limit(self):
        engine = PaperTradingEngine(capital=8, daily_loss_percent=1.0)
        engine.halted = True
        engine.halt_reason = "EMERGENCY_STOP"
        engine.halt_detail = "operator emergency stop"
        engine.cash = 4.9
        engine.daily_start_equity = 8.0
        engine.daily_loss_date = engine.daily_loss_date
        with self.assertRaisesRegex(RuntimeError, "daily paper loss"):
            engine.rearm_after_operator_stop()
        self.assertTrue(engine.halted)
        self.assertEqual(engine.halt_reason, "DAILY_MAX_LOSS")
        self.assertIn("daily", engine.halt_detail.lower())

    def test_data_gap_rearm_requires_flat_position_and_preserves_risk_limits(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        engine.halt_for_data_gap("AAA_USDT", 99.5)
        self.assertTrue(engine.halted)
        self.assertEqual(engine.halt_reason, "DATA_GAP")
        self.assertIsNone(engine.position)
        result = engine.rearm_after_data_gap()
        self.assertTrue(result["rearmed"])
        self.assertEqual(result["recovery"], "fresh_continuous_market_history")
        self.assertFalse(engine.halted)
        self.assertIsNone(engine.halt_reason)
        self.assertEqual(len(engine.closed_trades), 1)

    def test_data_gap_rearm_rejects_other_halts_and_open_positions(self):
        engine = PaperTradingEngine(capital=8)
        with self.assertRaises(RuntimeError):
            engine.rearm_after_data_gap()
        engine.process_scan([setup()])
        engine.halt_for_data_gap("AAA_USDT", 99.5)
        # Simulate corrupted/recovered state that still carries an open position.
        engine.position = {"symbol": "AAA_USDT"}
        with self.assertRaises(RuntimeError):
            engine.rearm_after_data_gap()
        self.assertTrue(engine.halted)
    def test_data_gap_flattens_and_latches_open_long_and_short_positions(self):
        for signal in ("BULLISH", "BEARISH"):
            with self.subTest(signal=signal):
                engine = PaperTradingEngine(
                    capital=8, fee_rate=0.0005, slippage_rate=0
                )
                engine.process_scan([setup(signal=signal)])
                reconnect_price = 99.5
                result = engine.halt_for_data_gap("AAA_USDT", reconnect_price)
                self.assertIsNotNone(result)
                self.assertTrue(result["halted"])
                self.assertEqual(result["halt_reason"], "DATA_GAP")
                self.assertEqual(result["trade"]["reason"], "DATA_GAP")
                self.assertEqual(result["trade"]["exit"], reconnect_price)
                if signal == "BULLISH":
                    self.assertEqual(result["trade"]["max_adverse_price"], reconnect_price)
                    self.assertGreater(result["trade"]["mae_percent"], 0)
                else:
                    self.assertEqual(result["trade"]["max_favorable_price"], reconnect_price)
                    self.assertGreater(result["trade"]["mfe_percent"], 0)
                self.assertIsNone(engine.position)
                restored = PaperTradingEngine.restore_state(engine.export_state())
                self.assertTrue(restored.halted)
                self.assertEqual(restored.halt_reason, "DATA_GAP")
                blocked = restored.process_scan([setup("BBB_USDT")])
                self.assertTrue(blocked["halted"])
                self.assertEqual(blocked["events"], [])

    def test_data_gap_does_not_close_a_different_symbol_or_create_position(self):
        engine = PaperTradingEngine(capital=8)
        self.assertIsNone(engine.halt_for_data_gap("AAA_USDT", 100))
        engine.process_scan([setup()])
        self.assertIsNone(engine.halt_for_data_gap("BBB_USDT", 100))
        self.assertIsNotNone(engine.position)
        with self.assertRaises(ValueError):
            engine.halt_for_data_gap("AAA_USDT", float("nan"))
        self.assertIsNotNone(engine.position)

    def test_trade_excursion_metrics_track_long_and_short_price_paths(self):
        long_engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        long_engine.process_scan([setup()])
        long_entry = long_engine.position["entry"]
        long_engine.process_tick("AAA_USDT", long_entry + 0.5)
        long_engine.process_tick("AAA_USDT", long_entry - 0.25)
        long_trade = long_engine.process_tick(
            "AAA_USDT", long_engine.position["stop"] - 0.01
        )["trade"]
        self.assertGreater(long_trade["mfe_percent"], 0)
        self.assertGreater(long_trade["mae_percent"], 0)
        self.assertGreater(long_trade["max_favorable_price"],
                           long_trade["entry"])
        self.assertLess(long_trade["max_adverse_price"],
                        long_trade["entry"])

        short_engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        short_engine.process_scan([setup(signal="BEARISH")])
        short_entry = short_engine.position["entry"]
        short_engine.process_tick("AAA_USDT", short_entry - 0.5)
        short_engine.process_tick("AAA_USDT", short_entry + 0.25)
        short_trade = short_engine.process_tick(
            "AAA_USDT", short_engine.position["stop"] + 0.01
        )["trade"]
        self.assertGreater(short_trade["mfe_percent"], 0)
        self.assertGreater(short_trade["mae_percent"], 0)
        self.assertLess(short_trade["max_favorable_price"],
                        short_trade["entry"])
        self.assertGreater(short_trade["max_adverse_price"],
                           short_trade["entry"])

    def test_tick_level_stop_closes_long_and_short_positions(self):
        long_engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        long_engine.process_scan([setup()])
        long_position = dict(long_engine.position)
        event = long_engine.process_tick("AAA_USDT", long_position["stop"] - 0.1)
        self.assertEqual(event["trade"]["reason"], "STOP_TICK")
        self.assertLessEqual(event["trade"]["exit"], long_position["stop"])

        short_engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        short_engine.process_scan([setup(signal="BEARISH")])
        short_position = dict(short_engine.position)
        event = short_engine.process_tick("AAA_USDT", short_position["stop"] + 0.1)
        self.assertEqual(event["trade"]["reason"], "STOP_TICK")
        self.assertGreaterEqual(event["trade"]["exit"], short_position["stop"])

    def test_tick_target_activates_trailing_and_later_retracement_closes(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        position = dict(engine.position)
        event = engine.process_tick("AAA_USDT", position["target"] + 0.1)
        self.assertIsNone(event)
        self.assertIsNotNone(engine.position)
        self.assertTrue(engine.position["trailing_active"])
        first_stop = engine.position["stop"]
        self.assertGreater(first_stop, position["entry"])
        self.assertIsNone(engine.process_tick("AAA_USDT", position["target"] + 1.0))
        self.assertGreaterEqual(engine.position["stop"], first_stop)
        closed = engine.process_tick("AAA_USDT", engine.position["stop"] - 0.01)
        self.assertEqual(closed["trade"]["reason"], "TRAILING_STOP_TICK")
        self.assertIsNone(engine.position)

    def test_trailing_state_survives_restart_without_losing_protection(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        position = dict(engine.position)
        engine.process_tick("AAA_USDT", position["target"] + 0.2)
        saved = engine.export_state()
        restored = PaperTradingEngine.restore_state(saved)
        self.assertTrue(restored.position["trailing_active"])
        self.assertEqual(restored.position["best_price"],
                         engine.position["best_price"])
        self.assertEqual(restored.position["stop"], engine.position["stop"])
        closed = restored.process_tick(
            "AAA_USDT", restored.position["stop"] - 0.01
        )
        self.assertEqual(closed["trade"]["reason"], "TRAILING_STOP_TICK")

    def test_target_does_not_claim_profit_before_fees_are_covered(self):
        engine = PaperTradingEngine(capital=8, fee_rate=0.0005, slippage_rate=0)
        engine.process_scan([setup()])
        # Simulate a sudden fee-rate change after entry; the target must not
        # activate trailing protection until the round-trip cost is covered.
        engine.fee_rate = 0.05
        position = dict(engine.position)
        # Model the corresponding high entry fee in the already-open position.
        engine.position["fees_entry"] = (
            engine.position["entry"] * engine.position["quantity"] * engine.fee_rate
        )
        position = dict(engine.position)
        event = engine.process_tick("AAA_USDT", position["target"] + 0.1)
        self.assertIsNone(event)
        self.assertFalse(engine.position["trailing_active"])
        self.assertEqual(engine.position["stop"], position["stop"])

    def test_tick_reconciliation_ignores_other_symbols_and_bad_prices(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        self.assertIsNone(engine.process_tick("BBB_USDT", 98.0))
        with self.assertRaises(ValueError):
            engine.process_tick("AAA_USDT", float("nan"))
        self.assertIsNotNone(engine.position)

    def test_restore_rejects_inconsistent_position_accounting(self):
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([setup()])
        snapshot = engine.export_state()
        self.assertIsNotNone(snapshot["position"])
        for field, mutate in (
            ("notional", lambda p: p.__setitem__("notional", p["notional"] * 2)),
            ("fees_entry", lambda p: p.__setitem__("fees_entry", p["fees_entry"] + 1)),
            ("risk_budget", lambda p: p.__setitem__("risk_budget", p["risk_limit"] + 1)),
        ):
            with self.subTest(field=field):
                corrupted = engine.export_state()
                mutate(corrupted["position"])
                with self.assertRaises(ValueError):
                    PaperTradingEngine.restore_state(corrupted)

    def test_equity_includes_adverse_exit_slippage_for_long_and_short(self):
        for signal in ("BULLISH", "BEARISH"):
            with self.subTest(signal=signal):
                engine = PaperTradingEngine(
                    capital=8, fee_rate=0.001, slippage_rate=0.002
                )
                engine.process_scan([setup(signal=signal)])
                position = engine.position
                mark = position["last_price"]
                adverse_exit = mark * (
                    1 - engine.slippage_rate if signal == "BULLISH"
                    else 1 + engine.slippage_rate
                )
                direction = 1 if signal == "BULLISH" else -1
                expected = (
                    engine.cash
                    + (adverse_exit - position["entry"])
                    * position["quantity"] * direction
                    - adverse_exit * position["quantity"] * engine.fee_rate
                )
                self.assertAlmostEqual(engine.equity, expected)
                optimistic = (
                    engine.cash
                    + (mark - position["entry"]) * position["quantity"] * direction
                    - mark * position["quantity"] * engine.fee_rate
                )
                self.assertLessEqual(engine.equity, optimistic + 1e-12)

    def test_recovered_open_position_is_flattened_on_first_fresh_tick(self):
        engine = PaperTradingEngine(
            capital=8, fee_rate=0.0005, slippage_rate=0
        )
        engine.process_scan([setup()])
        snapshot = engine.export_state()

        # Simulate a process restart while a paper position is still open.
        recovered = PaperTradingEngine.restore_state(snapshot)
        self.assertIsNotNone(recovered.position)
        reconnect_price = 97.25

        result = reconcile_paper_market_tick(
            recovered, "AAA_USDT", reconnect_price, gap_detected=True
        )

        self.assertIsNotNone(result)
        self.assertTrue(result["halted"])
        self.assertEqual(result["halt_reason"], "DATA_GAP")
        self.assertEqual(result["trade"]["reason"], "DATA_GAP")
        self.assertEqual(result["trade"]["exit"], reconnect_price)
        self.assertIsNone(recovered.position)

        # The persisted recovery result remains halted after another restart.
        persisted_again = PaperTradingEngine.restore_state(recovered.export_state())
        self.assertTrue(persisted_again.halted)
        self.assertEqual(persisted_again.halt_reason, "DATA_GAP")
        self.assertIsNone(persisted_again.position)


    def test_restore_migrates_exact_legacy_v4_missing_daily_fields(self):
        engine = PaperTradingEngine(capital=8)
        engine.cash = 7.92
        trade = {
            "symbol": "BTC_USDT", "side": "BULLISH",
            "entry": 100.0, "exit": 101.0, "quantity": 0.1,
            "net_pnl": 0.1, "reason": "TARGET",
        }
        engine.closed_trades = [dict(trade) for _ in range(15)]
        engine.scans = 27
        legacy = engine.export_state()
        legacy["schema_version"] = 4
        legacy.pop("state_saved_at_utc")
        legacy.pop("evaluation_audit")
        for field in (
            "daily_loss_percent", "daily_loss_date", "daily_start_equity",
            "max_trade_loss_usdt", "daily_loss_limit_usdt",
        ):
            legacy.pop(field)

        restored = PaperTradingEngine.restore_state(legacy)
        self.assertEqual(restored.cash, 7.92)
        self.assertEqual(len(restored.closed_trades), 15)
        self.assertEqual(restored.closed_trades, engine.closed_trades)
        self.assertEqual(restored.scans, 27)
        self.assertEqual(restored.daily_loss_percent, 1.0)
        self.assertEqual(restored.daily_start_equity, restored.equity)
        self.assertRegex(restored.daily_loss_date, r"^\d{4}-\d{2}-\d{2}$")
        self.assertFalse(restored.halted)
        # The one-time migration is durable and does not repeat on next launch.
        upgraded = restored.export_state()
        self.assertEqual(upgraded["schema_version"], 7)
        self.assertTrue({
            "daily_loss_percent", "daily_loss_date", "daily_start_equity"
        }.issubset(upgraded))
        again = PaperTradingEngine.restore_state(upgraded)
        self.assertEqual(again.closed_trades, engine.closed_trades)
        self.assertEqual(again.daily_start_equity, restored.daily_start_equity)

        # A real persisted emergency stop must survive the same migration.
        stopped = dict(legacy)
        stopped["halted"] = True
        stopped["halt_reason"] = "EMERGENCY_STOP"
        stopped["halt_detail"] = "operator emergency stop"
        recovered_stop = PaperTradingEngine.restore_state(stopped)
        self.assertTrue(recovered_stop.halted)
        self.assertEqual(recovered_stop.halt_reason, "EMERGENCY_STOP")
        self.assertEqual(recovered_stop.halt_detail, "operator emergency stop")
        self.assertEqual(len(recovered_stop.closed_trades), 15)

    def test_restore_does_not_accept_partial_or_unexpected_legacy_v4_schema(self):
        engine = PaperTradingEngine(capital=8)
        valid = engine.export_state()
        partial = dict(valid)
        partial.pop("daily_loss_date")
        with self.assertRaisesRegex(ValueError, "daily_loss_date"):
            PaperTradingEngine.restore_state(partial)

        unexpected = dict(valid)
        for field in (
            "daily_loss_percent", "daily_loss_date", "daily_start_equity"
        ):
            unexpected.pop(field)
        unexpected["unexpected_field"] = True
        with self.assertRaisesRegex(ValueError, "unexpected_field"):
            PaperTradingEngine.restore_state(unexpected)

    def test_restore_schema_diagnostics_report_version_and_field_names_only(self):
        engine = PaperTradingEngine(capital=8)
        valid = engine.export_state()

        unsupported = dict(valid, schema_version=99)
        with self.assertRaisesRegex(
                ValueError, r"schema_version 99.*supported versions: 1-7"):
            PaperTradingEngine.restore_state(unsupported)

        missing = dict(valid)
        missing.pop("daily_loss_date")
        missing["unexpected_private_payload"] = "must-not-be-echoed"
        with self.assertRaises(ValueError) as caught:
            PaperTradingEngine.restore_state(missing)
        message = str(caught.exception)
        self.assertIn("daily_loss_date", message)
        self.assertIn("unexpected_private_payload", message)
        self.assertNotIn("must-not-be-echoed", message)

    def test_restore_schema_diagnostics_distinguish_missing_and_invalid_version(self):
        for state, expected in (
            ({}, "schema_version is missing"),
            ({"schema_version": "4"}, "schema_version has invalid type str"),
            (None, "expected JSON object"),
        ):
            with self.subTest(state=state):
                with self.assertRaisesRegex(ValueError, expected):
                    PaperTradingEngine.restore_state(state)


if __name__ == "__main__":
    unittest.main()


    def test_per_trade_fixed_loss_limit_closes_open_position(self):
        engine = PaperTradingEngine(capital=8.0, max_trade_loss_usdt=1.0)
        opened = engine.process_scan([setup()])
        self.assertIsNotNone(opened["open_position"])
        engine.position["stop"] = 50.0
        engine.position["target"] = 150.0

        result = engine.process_tick("AAA_USDT", 30.0)

        self.assertIsNotNone(result)
        self.assertEqual(result["trade"]["reason"], "MAX_TRADE_LOSS")
        self.assertLessEqual(result["trade"]["net_pnl"], -1.0)
        self.assertIsNone(engine.position)

    def test_daily_loss_limit_is_fixed_three_usdt(self):
        engine = PaperTradingEngine(capital=8.0, daily_loss_limit_usdt=3.0)
        engine.daily_start_equity = 8.0
        self.assertEqual(engine.daily_loss_floor, 5.0)
        self.assertEqual(engine.daily_loss_limit_usdt, 3.0)

class PaperTraderRemainingRiskHeadroomTests(unittest.TestCase):
    def test_new_entry_is_clamped_to_remaining_daily_loss_headroom(self):
        engine = PaperTradingEngine(capital=8.0, daily_loss_limit_usdt=3.0)
        engine.cash = 5.5
        engine.daily_start_equity = 8.0
        remaining_headroom = engine.equity - engine.daily_loss_floor

        result = engine.process_scan([setup()])

        self.assertEqual(result["events"][0]["event"], "OPENED")
        position = result["open_position"]
        self.assertLessEqual(
            position["risk_budget"], remaining_headroom * 0.75 + 1e-10
        )
        self.assertLessEqual(position["risk_limit"], remaining_headroom * 0.75 + 1e-10)
        self.assertLessEqual(position["risk_limit"], 1.0 + 1e-10)


class PaperTradeExitSourceAuditTests(unittest.TestCase):
    @staticmethod
    def _position(**overrides):
        position = {
            "symbol": "AAA_USDT",
            "side": "BULLISH",
            "entry": 100.0,
            "last_price": 100.0,
            "stop": 99.0,
            "target": 104.0,
            "quantity": 0.01,
            "fees_entry": 0.0005,
            "entry_time_utc": "2026-12-07T00:00:00Z",
            "max_favorable_price": 100.0,
            "max_adverse_price": 100.0,
            "trailing_active": False,
            "atr": 0.8,
        }
        position.update(overrides)
        return position

    def test_initial_stop_is_explicitly_classified_as_live_tick_protection(self):
        engine = PaperTradingEngine(capital=8.0)
        engine.position = self._position()

        result = engine.process_tick("AAA_USDT", 98.9)

        self.assertEqual(result["trade"]["reason"], "STOP_TICK")
        self.assertEqual(result["trade"]["exit_source"], "LIVE_TICK_PROTECTION")

    def test_trailing_stop_is_explicitly_classified_as_live_tick_protection(self):
        engine = PaperTradingEngine(capital=8.0)
        engine.position = self._position(
            stop=101.0, trailing_active=True, best_price=102.0
        )

        result = engine.process_tick("AAA_USDT", 100.9)

        self.assertEqual(result["trade"]["reason"], "TRAILING_STOP_TICK")
        self.assertEqual(result["trade"]["exit_source"], "LIVE_TICK_PROTECTION")

    def test_normal_tick_does_not_close_position_without_protective_trigger(self):
        engine = PaperTradingEngine(capital=8.0)
        engine.position = self._position()

        result = engine.process_tick("AAA_USDT", 100.2)

        self.assertIsNone(result)
        self.assertIsNotNone(engine.position)

    def test_trade_summary_counts_exit_sources_separately_from_exit_reasons(self):
        summary = summarize_closed_trades([
            {"net_pnl": -0.1, "reason": "STOP_TICK",
             "exit_source": "LIVE_TICK_PROTECTION"},
            {"net_pnl": -0.2, "reason": "DATA_GAP",
             "exit_source": "POSITION_MARKET_STALE_WATCHDOG"},
        ])
        self.assertEqual(summary["reasons"], {"STOP_TICK": 1, "DATA_GAP": 1})
        self.assertEqual(summary["exit_sources"], {
            "LIVE_TICK_PROTECTION": 1,
            "POSITION_MARKET_STALE_WATCHDOG": 1,
        })


class PaperEvaluationAuditPersistenceTests(unittest.TestCase):

    def test_schema_v6_snapshot_migrates_without_fabricating_old_audit_evidence(self):
        current = PaperTradingEngine(capital=8).export_state()
        legacy_v6 = dict(current)
        legacy_v6["schema_version"] = 6
        legacy_v6.pop("evaluation_audit")
        restored = PaperTradingEngine.restore_state(legacy_v6)
        self.assertEqual(restored.evaluation_audit["risk_checks_total"], 0)
        self.assertEqual(restored.evaluation_audit["risk_checks_passed"], 0)
        upgraded = restored.export_state()
        self.assertEqual(upgraded["schema_version"], 7)
        self.assertIn("evaluation_audit", upgraded)
    def test_new_entry_audit_is_persisted_and_restored_with_schema_v7(self):
        engine = PaperTradingEngine(capital=8.0)
        result = engine.process_scan([setup()])
        self.assertEqual(result["events"][0]["event"], "OPENED")
        position = result["open_position"]
        self.assertEqual(position["entry_audit_version"], 1)
        self.assertIs(position["entry_data_validated"], True)
        self.assertTrue(position["entry_candle_open_time"])
        self.assertEqual(engine.evaluation_audit["risk_checks_total"], 1)
        self.assertEqual(engine.evaluation_audit["risk_checks_passed"], 1)

        snapshot = engine.export_state()
        self.assertEqual(snapshot["schema_version"], 7)
        restored = PaperTradingEngine.restore_state(snapshot)
        self.assertEqual(restored.evaluation_audit, engine.evaluation_audit)
        self.assertEqual(
            restored.position["entry_candle_open_time"],
            position["entry_candle_open_time"],
        )

    def test_corrupt_evaluation_audit_is_rejected(self):
        engine = PaperTradingEngine(capital=8.0)
        snapshot = engine.export_state()
        snapshot["evaluation_audit"]["risk_checks_passed"] = 1
        with self.assertRaises(ValueError):
            PaperTradingEngine.restore_state(snapshot)
