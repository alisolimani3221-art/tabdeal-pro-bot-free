"""Fail-closed, read-only evaluation of the paper strategy.

This module never enables trading. Missing audit evidence is reported as
unverified and can never be interpreted as a passing safety metric.
"""
import math
from datetime import datetime, timezone

MIN_CLOSED_TRADES = 100
MIN_OBSERVATION_DAYS = 30
MIN_PROFIT_FACTOR = 1.30
MAX_DRAWDOWN_PERCENT = 5.0


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _utc(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def evaluate_paper_performance(trades, initial_capital=8.0, audit=None):
    """Return metrics and a conservative readiness decision from closed paper trades."""
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    capital = _finite(initial_capital)
    if capital is None or capital <= 0:
        raise ValueError("initial_capital must be positive and finite")
    audit = audit if isinstance(audit, dict) else {}
    valid = []
    malformed = 0
    for item in trades:
        if not isinstance(item, dict):
            malformed += 1
            continue
        pnl = _finite(item.get("net_pnl"))
        if pnl is None:
            malformed += 1
            continue
        valid.append((item, pnl))

    wins = [p for _, p in valid if p > 0]
    losses = [p for _, p in valid if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    net = sum(p for _, p in valid)
    pf = gross_profit / gross_loss if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else None
    )

    equity = capital
    peak = capital
    max_dd = 0.0
    for _, pnl in valid:
        equity += pnl
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100.0)

    dates = [
        _utc(item.get("closed_at_utc"))
        for item, _ in valid
    ]
    dates = [value for value in dates if value is not None]
    observed_days = (
        (max(dates) - min(dates)).total_seconds() / 86400.0
        if len(dates) >= 2 else 0.0
    )

    # These are explicit audit counters, not guesses inferred from trade PnL.
    risk_checked = _finite(audit.get("risk_checks_total"))
    risk_passed = _finite(audit.get("risk_checks_passed"))
    duplicate_orders = _finite(audit.get("duplicate_orders"))
    invalid_data_trades = _finite(audit.get("invalid_data_trades"))
    risk_compliance = (
        risk_passed / risk_checked * 100.0
        if risk_checked is not None and risk_passed is not None
        and risk_checked > 0 and 0 <= risk_passed <= risk_checked
        else None
    )

    checks = {
        "minimum_trades": len(valid) >= MIN_CLOSED_TRADES,
        "minimum_observation_period": observed_days >= MIN_OBSERVATION_DAYS,
        "positive_net_pnl": net > 0,
        "profit_factor": pf is not None and pf >= MIN_PROFIT_FACTOR,
        "maximum_drawdown": max_dd <= MAX_DRAWDOWN_PERCENT,
        "risk_compliance": risk_compliance == 100.0,
        "no_duplicate_orders": duplicate_orders == 0,
        "no_invalid_data_trades": invalid_data_trades == 0,
    }
    ready = all(checks.values()) and malformed == 0
    return {
        "closed_trades": len(valid),
        "malformed_trades": malformed,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_percent": (len(wins) / len(valid) * 100.0) if valid else 0.0,
        "net_pnl": net,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": pf,
        "max_drawdown_percent": max_dd,
        "observed_days": observed_days,
        "risk_compliance_percent": risk_compliance,
        "duplicate_orders": duplicate_orders,
        "invalid_data_trades": invalid_data_trades,
        "checks": checks,
        "ready_for_manual_review": ready,
        "live_trading_authorized": False,
    }
