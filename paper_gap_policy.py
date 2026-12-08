"""Fail-closed classification of paper-position market-data recovery gaps."""

import math


MAX_CONTINUOUS_RECONNECT_SECONDS = 300.0


def reconnect_age_requires_flatten(age_seconds):
    """Treat unknown/long gaps as unsafe; permit only a measured short reconnect."""
    if isinstance(age_seconds, bool) or not isinstance(age_seconds, (int, float)):
        return True
    if not math.isfinite(age_seconds) or age_seconds < 0:
        return True
    return age_seconds > MAX_CONTINUOUS_RECONNECT_SECONDS


def position_recovery_requires_flatten(*, persisted_position,
                                       reconnect_age_seconds=None,
                                       risk_gap_detected=False):
    """Decide whether a recovered open paper position must be flattened.

    A position restored after an app-process restart is always reconciled
    conservatively. During an in-process reconnect, only an explicit candle
    risk gap or an unknown/over-five-minute outage forces a flatten. A reconnect within
    that window still invalidates candle analysis, but the first fresh tick is
    checked against normal protective and loss-limit logic.
    """
    if type(persisted_position) is not bool or type(risk_gap_detected) is not bool:
        raise ValueError("recovery flags must be booleans")
    if persisted_position or risk_gap_detected:
        return True
    return reconnect_age_requires_flatten(reconnect_age_seconds)


def effective_position_risk_gap(update, *, persisted_position_recovery=False,
                                reconnect_force_close=False):
    """Combine candle risk-gap evidence with explicit position recovery state."""
    if (type(persisted_position_recovery) is not bool
            or type(reconnect_force_close) is not bool):
        raise ValueError("recovery flags must be booleans")
    if not isinstance(update, dict):
        return True
    risk_gap = update.get("risk_gap_detected", update.get("gap_detected", False))
    if type(risk_gap) is not bool:
        return True
    return risk_gap or persisted_position_recovery or reconnect_force_close


def paper_data_gap_history_ready(*, halted, halt_reason, has_position,
                                market_history_ready):
    """Allow DATA_GAP recovery from validated history, even before a scan snapshot exists."""
    if (type(halted) is not bool or type(has_position) is not bool
            or type(market_history_ready) is not bool):
        return False
    return bool(
        halted and halt_reason == "DATA_GAP"
        and not has_position and market_history_ready
    )


def paper_halt_requires_worker_stop(*, halted, halt_reason):
    """Stop the stream only for terminal halts; DATA_GAP needs fresh bars to recover.

    A recoverable DATA_GAP closes any open paper position, but the public
    market-data worker must keep collecting fresh trades so the 23-candle
    continuity gate can be rebuilt. Unknown or malformed halt states fail closed.
    """
    if type(halted) is not bool:
        return True
    if not halted:
        return False
    return halt_reason != "DATA_GAP"


def paper_gap_watchdog_should_keep_worker(*, persistence_succeeded, halted,
                                         halt_reason, has_position):
    """Keep collecting after a watchdog DATA_GAP flatten; fail closed otherwise."""
    if (type(persistence_succeeded) is not bool
            or type(halted) is not bool or type(has_position) is not bool):
        return False
    return bool(
        persistence_succeeded and halted and halt_reason == "DATA_GAP"
        and not has_position
        and not paper_halt_requires_worker_stop(
            halted=halted, halt_reason=halt_reason
        )
    )


def paper_halt_should_preserve_existing_lock(*, halted, halt_reason, has_position):
    """Preserve durable operator/risk halts instead of relabeling them as exceptions."""
    if type(halted) is not bool or type(has_position) is not bool:
        return False
    return bool(
        halted and not has_position
        and halt_reason in ("MAX_LOSS", "DAILY_MAX_LOSS", "EMERGENCY_STOP")
    )
