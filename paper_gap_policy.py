"""Fail-closed classification of paper-position market-data recovery gaps."""

import math


MAX_CONTINUOUS_RECONNECT_SECONDS = 30.0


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
    risk gap or an unknown/over-30-second outage forces a flatten. A short
    reconnect still invalidates candle analysis, but the first fresh tick is
    checked against the normal stop, target, trailing and loss-limit logic.
    """
    if type(persisted_position) is not bool or type(risk_gap_detected) is not bool:
        raise ValueError("recovery flags must be booleans")
    if persisted_position or risk_gap_detected:
        return True
    return reconnect_age_requires_flatten(reconnect_age_seconds)
