"""Read-only, explainable diagnostics for persisted paper risk locks."""
from datetime import datetime, time, timedelta, timezone
import math


def _finite_number(state, key):
    value = state.get(key)
    if isinstance(value, bool) or value is None:
        raise ValueError("{} is missing or invalid".format(key))
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("{} is not finite".format(key))
    return number


def _percent(state, key):
    value = _finite_number(state, key)
    if value <= 0 or value > 100:
        raise ValueError("{} is outside its valid range".format(key))
    return value


def build_paper_risk_diagnostic_lines(state, now=None):
    """Return read-only risk figures; never mutates or re-arms persisted state."""
    if not isinstance(state, dict):
        return ["وضعیت محاسبات ریسک آزمایشی: unavailable (invalid state)"]
    try:
        capital = _finite_number(state, "initial_capital")
        cash = _finite_number(state, "cash")
        daily_start = _finite_number(state, "daily_start_equity")
        daily_pct = _percent(state, "daily_loss_percent")
        cumulative_pct = _percent(state, "max_loss_percent")
        if capital <= 0 or daily_start <= 0 or cash < 0:
            raise ValueError("capital, daily baseline or cash is outside its valid range")
        has_position = state.get("position") is not None
        if now is None:
            current = datetime.now(timezone.utc)
        elif isinstance(now, datetime) and now.tzinfo is not None:
            current = now.astimezone(timezone.utc)
        else:
            raise ValueError("diagnostic clock must be timezone-aware")
        stored_day = state.get("daily_loss_date")
        if not isinstance(stored_day, str) or len(stored_day) != 10:
            raise ValueError("daily_loss_date is invalid")
        daily_floor = daily_start * (1.0 - daily_pct / 100.0)
        cumulative_floor = capital * (1.0 - cumulative_pct / 100.0)
        daily_loss = max(0.0, daily_start - cash)
        cumulative_loss = max(0.0, capital - cash)
        daily_period_current = stored_day == current.date().isoformat()
        daily_active = cash <= daily_floor
        cumulative_active = cash <= cumulative_floor
        next_utc = datetime.combine(
            current.date() + timedelta(days=1), time.min, tzinfo=timezone.utc
        )
        local_reset = next_utc.astimezone()
        return [
            "سرمایه اولیه آزمایشی (USDT): {:.8f}".format(capital),
            "موجودی نقدی آزمایشی (USDT): {:.8f}".format(cash),
            "مبنای محاسبه زیان روز UTC: " + stored_day,
            "وضعیت تاریخ مبنای روز UTC: " + ("CURRENT" if daily_period_current else "STALE_SNAPSHOT"),
            "سرمایه مبنای روز UTC (USDT): {:.8f}".format(daily_start),
            "سقف زیان روزانه: {:.4f}%".format(daily_pct),
            "مرز توقف زیان روزانه (USDT): {:.8f}".format(daily_floor),
            "زیان روزانه فعلی (USDT): {:.8f}".format(daily_loss),
            "وضعیت عددی سقف زیان روزانه: " + (
                ("ACTIVE" if daily_active else "CLEAR")
                if daily_period_current else "STALE_SNAPSHOT (روز جاری تأیید نشده)"
            ),
            "مرز توقف زیان تجمعی (USDT): {:.8f}".format(cumulative_floor),
            "سقف زیان تجمعی: {:.4f}%".format(cumulative_pct),
            "زیان تجمعی فعلی (USDT): {:.8f}".format(cumulative_loss),
            "وضعیت عددی سقف زیان تجمعی: " + ("ACTIVE" if cumulative_active else "CLEAR"),
            "وجود موقعیت آزمایشی باز: " + str(has_position),
            "بازنشانی بعدی روز UTC: " + next_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
            "زمان محلی بازنشانی بعدی: " + local_reset.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "علت ثبت‌شده توقف موتور: " + str(state.get("halt_reason") or "NONE"),
            "جزئیات ثبت‌شده توقف موتور: " + str(state.get("halt_detail") or "NONE")[:180],
            "توضیح: این محاسبات فقط‌خواندنی هستند و قفل یا تاریخچه را تغییر نمی‌دهند.",
        ]
    except (TypeError, ValueError, OverflowError) as exc:
        return ["وضعیت محاسبات ریسک آزمایشی: ERROR: {}".format(str(exc)[:180])]
