"""Regression coverage for the production (non-stubbed) analysis path.

This exercises the same real analyzer composition used by the Android worker:
analyze_klines -> analyze_multi_timeframe. It is deterministic synthetic data,
uses no exchange connection or credentials, and cannot submit orders.
"""
import math
import unittest

from multi_timeframe import analyze_multi_timeframe
from risk_analysis import analyze_klines


class ProductionAnalysisPipelineTests(unittest.TestCase):
    def test_real_indicator_and_multi_timeframe_pipeline_accepts_contiguous_history(self):
        rows = []
        previous_close = 100.0
        # 24 hours of deterministic, non-flat minute candles plus one forming
        # candle. OHLC ranges include each open and close; timestamps are aligned.
        for index in range(24 * 60 + 1):
            close = (
                100.0
                + 0.001 * index
                + 0.03 * math.sin(index * 0.7)
                + 0.01 * math.sin(index * 0.13)
            )
            open_price = previous_close
            high = max(open_price, close) + 0.02
            low = min(open_price, close) - 0.02
            rows.append([
                index * 60_000, open_price, high, low, close, 1.0,
            ])
            previous_close = close

        now_ms = len(rows) * 60_000
        result = analyze_multi_timeframe(
            rows,
            now_ms,
            lambda candles: analyze_klines(
                candles, max_missing_intervals=3
            ),
        )

        self.assertIn(result["signal"], ("BULLISH", "BEARISH", "NEUTRAL"))
        self.assertEqual(result["closed_candles"], 24 * 60)
        self.assertTrue(math.isfinite(result["price"]))
        self.assertTrue(math.isfinite(result["sma10"]))
        self.assertTrue(math.isfinite(result["sma20"]))
        self.assertTrue(math.isfinite(result["rsi14"]))
        self.assertTrue(math.isfinite(result["atr14"]))

        status = result["timeframe_analysis"]
        self.assertTrue(status["ready"])
        self.assertEqual(status["closed_candles"]["1"], 24 * 60)
        self.assertEqual(status["closed_candles"]["5"], 24 * 60 // 5)
        self.assertEqual(status["closed_candles"]["15"], 24 * 60 // 15)
        self.assertIn(status["signals"]["5"], ("BULLISH", "BEARISH", "NEUTRAL"))
        self.assertIn(status["signals"]["15"], ("BULLISH", "BEARISH", "NEUTRAL"))
        self.assertIsInstance(status["entry_trigger"], bool)

    def test_real_analyzer_rejects_discontinuous_history(self):
        rows = []
        for index in range(80):
            price = 100.0 + index * 0.01
            rows.append([
                index * 60_000, price, price + 0.1,
                price - 0.1, price, 1.0,
            ])
        # Remove four completed minutes without changing later timestamps;
        # production explicitly allows at most three missing intervals.
        del rows[35:39]
        with self.assertRaisesRegex(ValueError, "bounded gap"):
            analyze_klines(rows, max_missing_intervals=3)


if __name__ == "__main__":
    unittest.main()
