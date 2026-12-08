import unittest

from paper_gap_policy import (
    MAX_CONTINUOUS_RECONNECT_SECONDS,
    effective_position_risk_gap,
    paper_data_gap_history_ready,
    position_recovery_requires_flatten,
    reconnect_age_requires_flatten,
    paper_halt_requires_worker_stop,
    paper_halt_should_preserve_existing_lock,
    paper_gap_watchdog_should_keep_worker,
)


class PaperGapPolicyTests(unittest.TestCase):
    def test_short_measured_reconnect_does_not_force_flatten(self):
        for age in (0, 1, 15, 30, 45, 180, MAX_CONTINUOUS_RECONNECT_SECONDS):
            with self.subTest(age=age):
                self.assertFalse(reconnect_age_requires_flatten(age))
                self.assertFalse(position_recovery_requires_flatten(
                    persisted_position=False,
                    reconnect_age_seconds=age,
                    risk_gap_detected=False,
                ))

    def test_long_or_unknown_reconnect_requires_flatten(self):
        for age in (300.001, 600, None, float("nan"), float("inf"), -1, True, "unknown"):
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

    def test_bounded_candle_gap_does_not_override_safe_short_reconnect(self):
        update = {"gap_detected": True, "risk_gap_detected": False}
        self.assertFalse(effective_position_risk_gap(update))
        self.assertTrue(effective_position_risk_gap(
            update, persisted_position_recovery=True
        ))
        self.assertTrue(effective_position_risk_gap(
            update, reconnect_force_close=True
        ))

    def test_hard_candle_gap_and_legacy_gap_flag_remain_fail_closed(self):
        self.assertTrue(effective_position_risk_gap({
            "gap_detected": True, "risk_gap_detected": True,
        }))
        self.assertTrue(effective_position_risk_gap({"gap_detected": True}))
        self.assertFalse(effective_position_risk_gap({"gap_detected": False}))

    def test_malformed_gap_diagnostics_fail_closed(self):
        self.assertTrue(effective_position_risk_gap(None))
        self.assertTrue(effective_position_risk_gap({
            "gap_detected": True, "risk_gap_detected": "false",
        }))

    def test_recovery_flags_must_be_boolean(self):
        for value in (1, "yes", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                position_recovery_requires_flatten(
                    persisted_position=value,
                    reconnect_age_seconds=1,
                    risk_gap_detected=False,
                )


    def test_data_gap_recovery_depends_on_contiguous_history_not_scan_snapshot(self):
        # The stream may have a ready builder before the coordinator has emitted
        # its next technical snapshot. Recovery must not be hidden behind a
        # non-empty candidate-snapshot check in the scan loop.
        self.assertTrue(paper_data_gap_history_ready(
            halted=True, halt_reason="DATA_GAP",
            has_position=False, market_history_ready=True,
        ))
        self.assertFalse(paper_data_gap_history_ready(
            halted=True, halt_reason="DATA_GAP",
            has_position=False, market_history_ready=False,
        ))
        self.assertFalse(paper_data_gap_history_ready(
            halted=True, halt_reason="DATA_GAP",
            has_position=True, market_history_ready=True,
        ))
        self.assertFalse(paper_data_gap_history_ready(
            halted=True, halt_reason="EMERGENCY_STOP",
            has_position=False, market_history_ready=True,
        ))
        self.assertFalse(paper_data_gap_history_ready(
            halted="true", halt_reason="DATA_GAP",
            has_position=False, market_history_ready=True,
        ))

    def test_data_gap_halt_keeps_stream_alive_for_history_rebuild(self):
        self.assertFalse(paper_halt_requires_worker_stop(
            halted=True, halt_reason="DATA_GAP"
        ))

    def test_terminal_or_unknown_halts_stop_worker_fail_closed(self):
        for reason in (
            "EMERGENCY_STOP", "DAILY_MAX_LOSS", "MAX_LOSS",
            "UNKNOWN", None, "",
        ):
            with self.subTest(reason=reason):
                self.assertTrue(paper_halt_requires_worker_stop(
                    halted=True, halt_reason=reason
                ))
        self.assertTrue(paper_halt_requires_worker_stop(
            halted="true", halt_reason="DATA_GAP"
        ))
        self.assertFalse(paper_halt_requires_worker_stop(
            halted=False, halt_reason=None
        ))



    def test_stale_position_watchdog_keeps_worker_after_persisted_data_gap_flatten(self):
        self.assertTrue(paper_gap_watchdog_should_keep_worker(
            persistence_succeeded=True, halted=True,
            halt_reason="DATA_GAP", has_position=False,
        ))

    def test_stale_position_watchdog_stops_for_terminal_locks_or_failed_persistence(self):
        cases = (
            (False, True, "DATA_GAP", False),
            (True, True, "EMERGENCY_STOP", False),
            (True, True, "DAILY_MAX_LOSS", False),
            (True, True, "DATA_GAP", True),
            (True, False, None, False),
        )
        for persistence, halted, reason, has_position in cases:
            with self.subTest(persistence=persistence, reason=reason):
                self.assertFalse(paper_gap_watchdog_should_keep_worker(
                    persistence_succeeded=persistence, halted=halted,
                    halt_reason=reason, has_position=has_position,
                ))

    def test_malformed_watchdog_state_fails_closed(self):
        self.assertFalse(paper_gap_watchdog_should_keep_worker(
            persistence_succeeded=1, halted=True,
            halt_reason="DATA_GAP", has_position=False,
        ))


    def test_existing_terminal_risk_locks_are_not_relabelled_as_emergency_errors(self):
        for reason in ("MAX_LOSS", "DAILY_MAX_LOSS", "EMERGENCY_STOP"):
            with self.subTest(reason=reason):
                self.assertTrue(paper_halt_should_preserve_existing_lock(
                    halted=True, halt_reason=reason, has_position=False
                ))

    def test_existing_lock_is_not_preserved_when_position_remains_open(self):
        self.assertFalse(paper_halt_should_preserve_existing_lock(
            halted=True, halt_reason="MAX_LOSS", has_position=True
        ))
        self.assertFalse(paper_halt_should_preserve_existing_lock(
            halted=False, halt_reason=None, has_position=False
        ))
        self.assertFalse(paper_halt_should_preserve_existing_lock(
            halted="true", halt_reason="MAX_LOSS", has_position=False
        ))



if __name__ == "__main__":
    unittest.main()
