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


def _marked_equity(state, cash):
    """Match PaperTradingEngine.equity, including adverse exit costs."""
    position = state.get("position")
    if position is None:
        return cash, 0.0
    if not isinstance(position, dict):
        raise ValueError("open paper position is invalid")
    side = position.get("side")
    if side not in ("BULLISH", "BEARISH"):
        raise ValueError("open paper position side is invalid")
    entry = position.get("entry")
    mark = position.get("last_price")
    quantity = position.get("quantity")
    values = []
    for value, name in (
        (entry, "position entry"),
        (mark, "position last_price"),
        (quantity, "position quantity"),
    ):
        if isinstance(value, bool) or value is None:
            raise ValueError(name + " is invalid")
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            raise ValueError(name + " is invalid")
        values.append(number)
    entry, mark, quantity = values
    fee_rate = _finite_number(state, "fee_rate")
    slippage_rate = _finite_number(state, "slippage_rate")
    if not 0 <= fee_rate <= 0.05 or not 0 <= slippage_rate <= 0.01:
        raise ValueError("paper exit-cost assumptions are outside their valid range")
    direction = 1.0 if side == "BULLISH" else -1.0
    exit_price = mark * (1.0 - slippage_rate if side == "BULLISH"
                         else 1.0 + slippage_rate)
    gross = (exit_price - entry) * quantity * direction
    exit_fee = exit_price * quantity * fee_rate
    unrealized = gross - exit_fee
    equity = cash + unrealized
    if not math.isfinite(equity):
        raise ValueError("marked paper equity is not finite")
    return equity, unrealized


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
        equity, unrealized_pnl = _marked_equity(state, cash)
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
        daily_loss = max(0.0, daily_start - equity)
        cumulative_loss = max(0.0, capital - equity)
        daily_period_current = stored_day == current.date().isoformat()
        daily_active = equity <= daily_floor
        cumulative_active = equity <= cumulative_floor
        next_utc = datetime.combine(
            current.date() + timedelta(days=1), time.min, tzinfo=timezone.utc
        )
        local_reset = next_utc.astimezone()
        position = state.get("position")
        position_lines = []
        if isinstance(position, dict):
            position_symbol = str(position.get("symbol") or "ثبت‌نشده")[:32]
            position_side = str(position.get("side") or "ثبت‌نشده")
            position_lines.extend([
                "نماد موقعیت آزمایشی باز: " + position_symbol,
                "جهت موقعیت باز: " + (
                    "خرید" if position_side == "BULLISH" else
                    "فروش" if position_side == "BEARISH" else position_side[:24]
                ),
            ])
            for key, label in (
                ("entry", "قیمت ورود موقعیت باز"),
                ("last_price", "آخرین قیمت موقعیت باز"),
                ("stop", "حد ضرر موقعیت باز"),
                ("target", "هدف قیمتی موقعیت باز"),
            ):
                value = position.get(key)
                try:
                    number = float(value)
                    if isinstance(value, bool) or not math.isfinite(number) or number <= 0:
                        raise ValueError("invalid")
                    rendered = "{:.8g}".format(number)
                except (TypeError, ValueError, OverflowError):
                    rendered = "ثبت‌نشده"
                position_lines.append(label + ": " + rendered)
        cumulative_headroom = max(0.0, equity - cumulative_floor)
        daily_headroom = (
            max(0.0, equity - daily_floor) if daily_period_current else None
        )
        return [
            "سرمایه اولیه آزمایشی (USDT): {:.8f}".format(capital),
            "موجودی نقدی آزمایشی (USDT): {:.8f}".format(cash),
            "ارزش تخمینی حساب مجازی با هزینه خروج (USDT): {:.8f}".format(equity),
            "سود/زیان تحقق‌نیافته پس از هزینه خروج (USDT): {:+.8f}".format(unrealized_pnl),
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
            "فاصله ارزش حساب تا مرز توقف تجمعی (USDT): {:.8f}".format(cumulative_headroom),
            "فاصله ارزش حساب تا مرز توقف روزانه (USDT): ".format() + (
                "{:.8f}".format(daily_headroom) if daily_headroom is not None
                else "تاریخ مبنای روز جاری نیست"
            ),
            "وجود موقعیت آزمایشی باز: " + str(has_position),
            *position_lines,
            "بازنشانی بعدی روز UTC: " + next_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
            "زمان محلی بازنشانی بعدی: " + local_reset.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "علت ثبت‌شده توقف موتور: " + str(state.get("halt_reason") or "NONE"),
            "جزئیات ثبت‌شده توقف موتور: " + str(state.get("halt_detail") or "NONE")[:180],
            "توضیح: این محاسبات فقط‌خواندنی هستند و قفل یا تاریخچه را تغییر نمی‌دهند.",
        ]
    except (TypeError, ValueError, OverflowError) as exc:
        return ["وضعیت محاسبات ریسک آزمایشی: ERROR: {}".format(str(exc)[:180])]
