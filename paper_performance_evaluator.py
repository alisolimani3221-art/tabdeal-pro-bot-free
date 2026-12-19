"""Fail-closed, read-only evaluation of audited paper-strategy trades."""
import math
import re
from datetime import datetime, timezone

MIN_CLOSED_TRADES = 100
MIN_OBSERVATION_DAYS = 30
MIN_PROFIT_FACTOR = 1.30
MAX_DRAWDOWN_PERCENT = 5.0
_SYMBOL_RE = re.compile(r"[A-Z0-9]+_?USDT\Z")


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


def _audit_count(audit, key):
    value = audit.get(key)
    return value if type(value) is int and value >= 0 else None


def evaluate_paper_performance(trades, initial_capital=8.0, audit=None):
    """Evaluate only fully timestamped, risk-audited trades from the new engine."""
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    capital = _finite(initial_capital)
    if capital is None or capital <= 0:
        raise ValueError("initial_capital must be positive and finite")
    audit = audit if isinstance(audit, dict) else {}
    audited = []
    malformed = 0
    legacy_unverified = 0
    invalid_data_trades = 0
    for item in trades:
        if not isinstance(item, dict):
            malformed += 1
            continue
        marker = item.get("entry_audit_version")
        if type(marker) is not int or marker != 1:
            legacy_unverified += 1
            continue
        candle_key = item.get("entry_candle_open_time")
        symbol = item.get("symbol")
        try:
            candle_timestamp = int(candle_key)
        except (TypeError, ValueError, OverflowError):
            candle_timestamp = 0
        if (item.get("entry_data_validated") is not True
                or not isinstance(candle_key, str) or candle_timestamp <= 0
                or not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol)):
            invalid_data_trades += 1
            continue
        pnl = _finite(item.get("net_pnl"))
        closed_at = _utc(item.get("closed_at_utc"))
        entered_at = _utc(item.get("entry_time_utc"))
        risk_budget = _finite(item.get("risk_budget"))
        risk_limit = _finite(item.get("risk_limit"))
        leverage = item.get("leverage")
        if (pnl is None or closed_at is None or entered_at is None
                or closed_at < entered_at
                or risk_budget is None or risk_limit is None
                or risk_budget <= 0 or risk_limit <= 0
                or risk_budget > risk_limit + max(1e-12, risk_limit * 1e-8)
                or type(leverage) is not int or not 1 <= leverage <= 3):
            malformed += 1
            continue
        audited.append((item, pnl, closed_at))

    # Equity curve and drawdown must follow execution chronology, not storage order.
    audited.sort(key=lambda row: row[2])

    wins = [p for _, p, _ in audited if p > 0]
    losses = [p for _, p, _ in audited if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    net = sum(p for _, p, _ in audited)
    pf = gross_profit / gross_loss if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else None
    )

    equity = capital
    peak = capital
    max_dd = 0.0
    for _, pnl, _ in audited:
        equity += pnl
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100.0)

    dates = [closed_at for _, _, closed_at in audited]
    observed_days = (
        (max(dates) - min(dates)).total_seconds() / 86400.0
        if len(dates) >= 2 else 0.0
    )

    keys = [(item["symbol"], item["entry_candle_open_time"])
            for item, _, _ in audited]
    duplicate_orders_count = _audit_count(audit, "duplicate_orders")
    duplicate_orders = (
        max(duplicate_orders_count, len(keys) - len(set(keys)))
        if duplicate_orders_count is not None else None
    )
    risk_checked = _audit_count(audit, "risk_checks_total")
    risk_passed = _audit_count(audit, "risk_checks_passed")
    risk_compliance = (
        risk_passed / risk_checked * 100.0
        if risk_checked is not None and risk_passed is not None
        and risk_checked > 0 and risk_passed <= risk_checked
        else None
    )
    invalid_count = _audit_count(audit, "invalid_data_trades")
    if invalid_count is None:
        invalid_data_trades = max(invalid_data_trades, 1)
    else:
        invalid_data_trades = max(invalid_data_trades, invalid_count)

    no_open_position = audit.get("open_position") is False
    risk_audit_covers_all_closed = (
        risk_checked is not None and risk_passed is not None
        and risk_checked >= len(audited) and risk_passed >= len(audited)
    )
    checks = {
        "minimum_trades": len(audited) >= MIN_CLOSED_TRADES,
        "minimum_observation_period": observed_days >= MIN_OBSERVATION_DAYS,
        "positive_net_pnl": net > 0,
        "profit_factor": pf is not None and pf >= MIN_PROFIT_FACTOR,
        "maximum_drawdown": max_dd <= MAX_DRAWDOWN_PERCENT,
        "risk_compliance": (
            risk_compliance == 100.0 and risk_audit_covers_all_closed
        ),
        "no_duplicate_orders": duplicate_orders is not None and duplicate_orders == 0,
        "no_invalid_data_trades": invalid_data_trades == 0,
        "no_open_position": no_open_position,
    }
    ready = all(checks.values()) and malformed == 0
    return {
        "closed_trades": len(audited),
        "legacy_unverified_trades": legacy_unverified,
        "malformed_trades": malformed,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_percent": len(wins) / len(audited) * 100.0 if audited else 0.0,
        "net_pnl": net,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": pf,
        "max_drawdown_percent": max_dd,
        "observed_days": observed_days,
        "risk_compliance_percent": risk_compliance,
        "risk_checks_total": risk_checked,
        "risk_checks_passed": risk_passed,
        "duplicate_orders": duplicate_orders,
        "invalid_data_trades": invalid_data_trades,
        "checks": checks,
        "ready_for_manual_review": ready,
        "live_trading_authorized": False,
    }
