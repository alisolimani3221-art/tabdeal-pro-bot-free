# CI trigger: smart MTF regression suite
import unittest

from multi_timeframe import (
    aggregate_closed_timeframes, analyze_multi_timeframe,
    TRADE_TIMEFRAMES_MINUTES,
)


def minute_rows(count=120):
    rows = []
    for index in range(count):
        timestamp = index * 60_000
        base = 100.0 + index * 0.01
        rows.append([timestamp, base, base + 0.2, base - 0.2,
                     base + 0.05, 2.0])
    return rows


class ClosedTimeframeAggregationTests(unittest.TestCase):
    def test_only_complete_five_and_fifteen_minute_bars_are_emitted(self):
        rows = minute_rows(120)
        result = aggregate_closed_timeframes(rows, now_ms=120 * 60_000)
        self.assertEqual(set(result), {5, 15})
        self.assertEqual([len(result[m]) for m in (5, 15)], [24, 8])
        first = result[5][0]
        self.assertEqual(first[0], 0)
        self.assertEqual(first[1], rows[0][1])
        self.assertEqual(first[2], max(row[2] for row in rows[:5]))
        self.assertEqual(first[3], min(row[3] for row in rows[:5]))
        self.assertEqual(first[4], rows[4][4])
        self.assertEqual(first[5], 10.0)

    def test_does_not_emit_timeframe_bar_before_its_close(self):
        rows = minute_rows(60)
        result = aggregate_closed_timeframes(rows, now_ms=59 * 60_000 + 30_000)
        self.assertEqual(len(result[5]), 11)
        self.assertEqual(len(result[15]), 3)

    def test_incomplete_leading_bucket_is_not_emitted(self):
        rows = minute_rows(60)[1:]
        result = aggregate_closed_timeframes(rows, now_ms=60 * 60_000)
        self.assertEqual(len(result[5]), 11)
        self.assertEqual(result[5][0][0], 5 * 60_000)

    def test_gap_skips_incomplete_higher_timeframe_buckets_but_duplicates_fail(self):
        rows = minute_rows(60)
        gapped = rows[:10] + rows[11:]
        result = aggregate_closed_timeframes(gapped, 60 * 60_000)
        self.assertEqual(len(result[5]), 11)
        self.assertEqual(len(result[15]), 3)
        with self.assertRaisesRegex(ValueError, "duplicate or out-of-order"):
            aggregate_closed_timeframes(rows[:10] + [rows[9]] + rows[10:], 60 * 60_000)

    def test_mtf_keeps_complete_bars_and_reports_one_bounded_minute_gap(self):
        rows = minute_rows(24 * 60)
        gapped = rows[:600] + rows[601:]
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 100.5,
                    "closed_candles": len(candles) - 1,
                    "sma10": 100.0, "sma20": 99.0,
                    "rsi14": 56.0, "atr14": 0.5,
                    "gap_count": 1, "missing_intervals": 1}
        result = analyze_multi_timeframe(
            gapped, now_ms=24 * 60 * 60_000, analyzer=stub_analyzer
        )
        status = result["timeframe_analysis"]
        self.assertTrue(status["ready"])
        self.assertTrue(status["agreement"])
        self.assertEqual(status["one_minute_gap_count"], 1)
        self.assertEqual(status["one_minute_missing_intervals"], 1)
        self.assertEqual(status["closed_candles"]["5"], 287)
        self.assertEqual(status["closed_candles"]["15"], 95)

    def test_invalid_ohlcv_and_server_clock_are_rejected(self):
        rows = minute_rows(60)
        broken = [list(row) for row in rows]
        broken[4][2] = float("nan")
        with self.assertRaisesRegex(ValueError, "finite"):
            aggregate_closed_timeframes(broken, 60 * 60_000)
        for clock in (True, 0, -1, "bad", 60000.5):
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                aggregate_closed_timeframes(rows, clock)

    def test_non_aligned_minute_timestamp_is_rejected(self):
        rows = minute_rows(60)
        rows[3][0] += 1
        with self.assertRaisesRegex(ValueError, "aligned"):
            aggregate_closed_timeframes(rows, 60 * 60_000)

    def test_three_timeframe_analyzer_requires_and_reports_full_agreement(self):
        rows = minute_rows(24 * 60)
        calls = []
        def stub_analyzer(candles, interval_ms=60_000):
            calls.append((len(candles) - 1, interval_ms))
            return {"signal": "BULLISH", "price": 100.5,
                    "closed_candles": len(candles) - 1,
                    "sma10": 100.0, "sma20": 99.0,
                    "rsi14": 56.0, "atr14": 0.5}
        result = analyze_multi_timeframe(
            rows, now_ms=24 * 60 * 60_000, analyzer=stub_analyzer
        )
        self.assertEqual(TRADE_TIMEFRAMES_MINUTES, (1, 5, 15))
        self.assertEqual(result["signal"], "BULLISH")
        self.assertTrue(result["timeframe_analysis"]["ready"])
        self.assertTrue(result["timeframe_analysis"]["agreement"])
        self.assertTrue(result["timeframe_analysis"]["entry_trigger"])
        self.assertEqual(result["timeframe_analysis"]["entry_trigger_direction"], "BULLISH")
        self.assertEqual(result["timeframe_analysis"]["atr14_by_timeframe"], {"1": 0.5})
        self.assertEqual(result["timeframe_analysis"]["required_minutes"], [1, 5, 15])
        self.assertEqual(
            result["timeframe_analysis"]["signals"],
            {"1": "BULLISH", "5": "BULLISH", "15": "BULLISH"},
        )
        self.assertEqual(
            result["timeframe_analysis"]["closed_candles"],
            {"1": 1439, "5": 288, "15": 96},
        )
        self.assertEqual(calls, [(1439, 60_000)])

    def test_one_minute_disagreement_forces_neutral(self):
        rows = minute_rows(24 * 60)
        def stub_analyzer(candles, interval_ms=60_000):
            direction = "BEARISH" if interval_ms == 60_000 else "BULLISH"
            return {"signal": direction, "price": 100.5,
                    "sma10": 100.0, "sma20": 99.0, "rsi14": 56.0,
                    "atr14": 0.5, "closed_candles": len(candles) - 1}
        result = analyze_multi_timeframe(
            rows, now_ms=24 * 60 * 60_000, analyzer=stub_analyzer
        )
        self.assertEqual(result["signal"], "BULLISH")
        self.assertTrue(result["timeframe_analysis"]["agreement"])
        self.assertTrue(result["timeframe_analysis"]["entry_trigger"])
        self.assertEqual(result["timeframe_analysis"]["signals"]["1"], "BEARISH")

    def test_aligned_five_and_fifteen_wait_when_one_minute_trigger_is_absent(self):
        rows = minute_rows(24 * 60)
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 99.5,
                    "sma10": 100.0, "sma20": 99.0,
                    "rsi14": 56.0, "atr14": 0.5,
                    "closed_candles": len(candles) - 1}
        result = analyze_multi_timeframe(
            rows, now_ms=24 * 60 * 60_000, analyzer=stub_analyzer
        )
        self.assertTrue(result["timeframe_analysis"]["agreement"])
        self.assertFalse(result["timeframe_analysis"]["entry_trigger"])
        self.assertEqual(result["timeframe_analysis"]["direction"], "BULLISH")
        self.assertEqual(result["signal"], "NEUTRAL")

    def test_three_closed_bars_per_higher_timeframe_are_enough(self):
        rows = minute_rows(23 * 60)
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 100.5,
                    "closed_candles": len(candles) - 1,
                    "sma10": 100.0, "rsi14": 56.0, "atr14": 0.5}
        result = analyze_multi_timeframe(
            rows, now_ms=23 * 60 * 60_000, analyzer=stub_analyzer
        )
        status = result["timeframe_analysis"]
        self.assertTrue(status["ready"])
        self.assertTrue(status["agreement"])
        self.assertEqual(status["closed_candles"]["5"], 276)
        self.assertEqual(status["closed_candles"]["15"], 92)
        self.assertEqual(status["signals"]["5"], "BULLISH")
        self.assertEqual(status["signals"]["15"], "BULLISH")

    def test_one_closed_fifteen_minute_bar_blocks_entry_until_two_bar_confirmation(self):
        rows = minute_rows(24)
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 100.5,
                    "closed_candles": len(candles) - 1,
                    "sma10": 100.0, "rsi14": 56.0, "atr14": 0.5}
        result = analyze_multi_timeframe(
            rows, now_ms=24 * 60_000, analyzer=stub_analyzer
        )
        status = result["timeframe_analysis"]
        self.assertTrue(status["ready"])
        self.assertFalse(status["agreement"])
        self.assertFalse(status["15m_confirmation_ready"])
        self.assertEqual(status["closed_candles"]["1"], 23)
        self.assertEqual(status["closed_candles"]["5"], 4)
        self.assertEqual(status["closed_candles"]["15"], 1)
        self.assertEqual(status["signals"]["5"], "BULLISH")
        self.assertEqual(status["signals"]["15"], "NEUTRAL")
        self.assertEqual(result["signal"], "NEUTRAL")

    def test_two_closed_fifteen_minute_bars_confirm_direction_without_three_bar_wait(self):
        rows = minute_rows(30)
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 100.5,
                    "closed_candles": len(candles) - 1,
                    "sma10": 100.0, "rsi14": 56.0, "atr14": 0.5}
        result = analyze_multi_timeframe(
            rows, now_ms=30 * 60_000, analyzer=stub_analyzer
        )
        status = result["timeframe_analysis"]
        self.assertTrue(status["ready"])
        self.assertTrue(status["agreement"])
        self.assertTrue(status["15m_confirmation_ready"])
        self.assertEqual(status["closed_candles"]["15"], 2)
        self.assertEqual(status["signals"]["15"], "BULLISH")

    def test_red_higher_timeframe_bodies_do_not_override_rising_close_structure(self):
        rows = minute_rows(23 * 60)
        # Flip the final complete 5m bucket's body direction without breaking OHLC.
        # Make the final 5m candle red by raising its open, while its close
        # remains above the previous 5m close: rising structure, red body.
        for index in (-15, -5):
            rows[index][1] += 0.15
            rows[index][2] = max(rows[index][1], rows[index][4]) + 0.2
            rows[index][3] = min(rows[index][1], rows[index][4]) - 0.2
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 100.5,
                    "closed_candles": len(candles) - 1,
                    "sma10": 100.0, "rsi14": 56.0, "atr14": 0.5}
        result = analyze_multi_timeframe(
            rows, now_ms=23 * 60 * 60_000, analyzer=stub_analyzer
        )
        self.assertTrue(result["timeframe_analysis"]["agreement"])
        self.assertEqual(result["timeframe_analysis"]["signals"]["5"], "BULLISH")
        self.assertEqual(result["timeframe_analysis"]["signals"]["15"], "BULLISH")
        self.assertEqual(result["signal"], "BULLISH")

    def test_missing_closed_fifteen_minute_bucket_blocks_agreement(self):
        rows = minute_rows(14)
        def stub_analyzer(candles, interval_ms=60_000):
            return {"signal": "BULLISH", "price": 100.0,
                    "sma10": 99.0, "rsi14": 56.0, "atr14": 0.5,
                    "closed_candles": len(candles) - 1}
        result = analyze_multi_timeframe(
            rows, now_ms=14 * 60_000, analyzer=stub_analyzer
        )
        self.assertFalse(result["timeframe_analysis"]["ready"])
        self.assertFalse(result["timeframe_analysis"]["agreement"])
        self.assertEqual(result["signal"], "NEUTRAL")


    def test_five_minute_risk_range_includes_gap_from_previous_close(self):
        rows = minute_rows(15)
        # First 5m bar closes at 100; the next completed bar gaps down to 95.
        for index in range(5):
            rows[index] = [index * 60_000, 100.0, 100.5, 99.5, 100.0, 1.0]
        for index in range(5, 10):
            rows[index] = [index * 60_000, 95.5, 96.0, 95.0, 95.5, 1.0]
        for index in range(10, 15):
            rows[index] = [index * 60_000, 96.0, 96.5, 95.5, 96.0, 1.0]

        def stub_analyzer(candles, interval_ms=60_000):
            return {
                "signal": "NEUTRAL", "price": 96.0,
                "closed_candles": 23, "sma10": 96.0,
                "sma20": 96.0, "rsi14": 50.0, "atr14": 0.5,
            }

        result = analyze_multi_timeframe(
            rows, now_ms=15 * 60_000, analyzer=stub_analyzer
        )
        self.assertEqual(
            result["timeframe_analysis"]["risk_range_by_timeframe"]["5"], 5.0
        )

if __name__ == "__main__":
    unittest.main()
