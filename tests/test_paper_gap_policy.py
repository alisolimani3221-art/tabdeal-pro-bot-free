import math
import unittest

from paper_gap_policy import (
    MAX_CONTINUOUS_RECONNECT_SECONDS,
    position_recovery_requires_flatten,
    reconnect_age_requires_flatten,
)


class PaperGapPolicyTests(unittest.TestCase):
    def test_short_measured_reconnect_does_not_force_flatten(self):
        for age in (0, 1, 15, MAX_CONTINUOUS_RECONNECT_SECONDS):
            with self.subTest(age=age):
                self.assertFalse(reconnect_age_requires_flatten(age))
                self.assertFalse(position_recovery_requires_flatten(
                    persisted_position=False,
                    reconnect_age_seconds=age,
                    risk_gap_detected=False,
                ))

    def test_long_or_unknown_reconnect_requires_flatten(self):
        for age in (30.001, 60, None, float("nan"), float("inf"), -1, True, "unknown"):
            with self.subTest(age=age):
                self.assertTrue(reconnect_age_requires_flatten(age))
                self.assertTrue(position_recovery_requires_flatten(
                    persisted_position=False,
                    reconnect_age_seconds=age,
                    risk_gap_detected=False,
                ))

    def test_process_restart_always_requires_position_reconciliation(self):
        self.assertTrue(position_recovery_requires_flatten(
            persisted_position=True,
            reconnect_age_seconds=0,
            risk_gap_detected=False,
        ))

    def test_confirmed_candle_risk_gap_always_requires_flatten(self):
        self.assertTrue(position_recovery_requires_flatten(
            persisted_position=False,
            reconnect_age_seconds=1,
            risk_gap_detected=True,
        ))

    def test_recovery_flags_must_be_boolean(self):
        for value in (1, "yes", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                position_recovery_requires_flatten(
                    persisted_position=value,
                    reconnect_age_seconds=1,
                    risk_gap_detected=False,
                )


if __name__ == "__main__":
    unittest.main()
