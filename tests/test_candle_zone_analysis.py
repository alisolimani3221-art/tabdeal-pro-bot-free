import unittest

from risk_analysis import _candle_zone_confirmation


def candles_for(side):
    rows = []
    lows = [98.0, 97.0, 96.0, 97.0, 95.0, 96.0, 97.0, 98.0, 97.0, 95.1]
    highs = [99.0, 98.0, 97.0, 98.0, 96.0, 97.0, 98.0, 99.0, 98.0, 97.0]
    for index, (low, high) in enumerate(zip(lows, highs)):
        opened = (low + high) / 2.0
        close = opened + 0.1
        if index == len(lows) - 1:
            opened, close = 96.0, 96.5
        rows.append([index * 60_000, opened, high, low, close, 10.0])

    if side == "BEARISH":
        rows = [[row[0], 200.0 - row[1], 200.0 - row[3],
                 200.0 - row[2], 200.0 - row[4], row[5]] for row in rows]
        # The final candle must reject the supply zone with an upper wick.
        rows[-1][1], rows[-1][2], rows[-1][3], rows[-1][4] = (
            104.0, 105.0, 103.0, 103.5
        )
    return rows


class CandleZoneConfirmationTests(unittest.TestCase):
    def test_bullish_demand_zone_requires_retest_and_rejection(self):
        result = _candle_zone_confirmation(candles_for("BULLISH"), 1.0, "BULLISH")
        self.assertTrue(result["zone_confirmed"])
        self.assertEqual(result["zone_type"], "DEMAND")
        self.assertTrue(result["zone_rejection"])
        self.assertLessEqual(result["zone_low"], result["zone_high"])

    def test_bearish_supply_zone_requires_retest_and_rejection(self):
        rows = candles_for("BEARISH")
        result = _candle_zone_confirmation(rows, 1.0, "BEARISH")
        self.assertTrue(result["zone_confirmed"])
        self.assertEqual(result["zone_type"], "SUPPLY")
        self.assertTrue(result["zone_rejection"])

    def test_no_direction_or_no_pivot_does_not_create_zone(self):
        rows = candles_for("BULLISH")
        self.assertFalse(_candle_zone_confirmation(rows, 1.0, "NEUTRAL")["zone_confirmed"])
        flat = [[i * 60_000, 100.0, 101.0, 99.0, 100.0, 1.0]
                for i in range(10)]
        self.assertFalse(_candle_zone_confirmation(flat, 1.0, "BULLISH")["zone_confirmed"])

    def test_non_rejection_touch_does_not_confirm_zone(self):
        rows = candles_for("BULLISH")
        rows[-1][1], rows[-1][4] = 96.5, 96.0
        result = _candle_zone_confirmation(rows, 1.0, "BULLISH")
        self.assertFalse(result["zone_confirmed"])


if __name__ == "__main__":
    unittest.main()
