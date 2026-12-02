"""Conservative paper-trading engine. It never sends exchange orders."""
import math
import re
import threading
from datetime import date, datetime, timezone

from multi_timeframe import TRADE_TIMEFRAMES_MINUTES


PAPER_SCAN_INTERVAL_SECONDS = 5.0


def paper_scan_due(now, last_scan):
    """Return whether a fresh paper scan is due on the monotonic clock."""
    if isinstance(now, bool) or isinstance(last_scan, bool):
        raise ValueError("scan timestamps must be finite numbers")
    try:
        current = float(now)
        previous = float(last_scan)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("scan timestamps must be finite numbers")
    if (not math.isfinite(current) or not math.isfinite(previous)
            or current < 0 or previous < 0):
        raise ValueError("scan timestamps must be finite nonnegative numbers")
    # A zero last-scan value means the first available fresh snapshot is due.
    return previous == 0.0 or current - previous >= PAPER_SCAN_INTERVAL_SECONDS


def _utc_date_key(now=None):
    """Return a validated UTC calendar-day key for deterministic daily limits."""
    if now is None:
        return datetime.now(timezone.utc).date().isoformat()
    if isinstance(now, datetime):
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("daily risk clock must be timezone-aware")
        return now.astimezone(timezone.utc).date().isoformat()
    if isinstance(now, date):
        return now.isoformat()
    if isinstance(now, str):
        try:
            parsed = date.fromisoformat(now)
        except ValueError:
            raise ValueError("daily risk date must be an ISO calendar date")
        if parsed.isoformat() != now:
            raise ValueError("daily risk date must be an ISO calendar date")
        return now
    raise ValueError("daily risk clock must be a date, aware datetime, or ISO date")


def _positive(value, name):
    if isinstance(value, bool) or value is None:
        raise ValueError("{} must be a positive finite number".format(name))
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("{} must be positive and finite".format(name))
    return number


def _utc_timestamp():
    """Return a compact, timezone-aware UTC timestamp for paper-trade auditing."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _parse_utc_timestamp(value, name):
    """Validate an optional persisted UTC timestamp without accepting naive times."""
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 40:
        raise ValueError("{} is invalid".format(name))
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("{} is invalid".format(name))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("{} must include a timezone".format(name))
    return parsed.astimezone(timezone.utc)



def summarize_closed_trades(trades, limit=10):
    """Return read-only performance and holding-time statistics for recent trades."""
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trade history must be a list")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("trade summary limit must be between 1 and 100")
    selected = list(trades[-limit:])
    values = []
    for trade in selected:
        if not isinstance(trade, dict):
            continue
        pnl = trade.get("net_pnl")
        if isinstance(pnl, bool):
            continue
        try:
            pnl = float(pnl)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(pnl):
            values.append((trade, pnl))
    wins = [pnl for _, pnl in values if pnl > 0]
    losses = [pnl for _, pnl in values if pnl < 0]
    flats = [pnl for _, pnl in values if pnl == 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    total_net = sum(pnl for _, pnl in values)
    fees = 0.0
    reasons = {}
    sides = {"BULLISH": {"count": 0, "wins": 0, "net_pnl": 0.0},
             "BEARISH": {"count": 0, "wins": 0, "net_pnl": 0.0}}
    duration_values = []
    duration_by_reason = {}
    for trade, pnl in values:
        for key in ("fees_entry", "fees_exit"):
            value = trade.get(key, 0.0)
            if isinstance(value, bool):
                continue
            try:
                parsed = float(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(parsed) and parsed >= 0:
                fees += parsed
        reason = str(trade.get("reason", "UNKNOWN"))[:40]
        reasons[reason] = reasons.get(reason, 0) + 1
        duration = trade.get("duration_seconds")
        if isinstance(duration, bool):
            duration = None
        else:
            try:
                duration = float(duration)
            except (TypeError, ValueError, OverflowError):
                duration = None
        if duration is not None and math.isfinite(duration) and duration >= 0:
            duration_values.append(duration)
            duration_by_reason.setdefault(reason, []).append(duration)
        side = trade.get("side")
        if isinstance(side, str) and side in sides:
            sides[side]["count"] += 1
            sides[side]["wins"] += int(pnl > 0)
            sides[side]["net_pnl"] += pnl

    def duration_stats(samples):
        ordered = sorted(samples)
        count = len(ordered)
        if not count:
            return {"count": 0, "average_seconds": None, "median_seconds": None,
                    "min_seconds": None, "max_seconds": None}
        middle = count // 2
        median = ordered[middle] if count % 2 else (
            ordered[middle - 1] + ordered[middle]
        ) / 2.0
        return {"count": count, "average_seconds": sum(ordered) / count,
                "median_seconds": median, "min_seconds": ordered[0],
                "max_seconds": ordered[-1]}

    return {
        "requested": sum(1 for trade in selected if isinstance(trade, dict)),
        "valid": len(values),
        "wins": len(wins), "losses": len(losses), "breakeven": len(flats),
        "win_rate_percent": 100.0 * len(wins) / len(values) if values else 0.0,
        "net_pnl": total_net,
        "average_net_pnl": total_net / len(values) if values else 0.0,
        "average_win": sum(wins) / len(wins) if wins else 0.0,
        "average_loss": sum(losses) / len(losses) if losses else 0.0,
        "gross_profit": gross_profit, "gross_loss": gross_loss,
        "profit_factor": gross_profit / gross_loss if gross_loss else None,
        "fees_total": fees, "reasons": reasons, "sides": sides,
        "holding_time": duration_stats(duration_values),
        "holding_time_by_reason": {
            reason: duration_stats(samples)
            for reason, samples in sorted(duration_by_reason.items())
        },
    }


def prepare_live_market_snapshot(technical, live_price):
    """Use the latest validated trade as the live mark/entry, not a stale close.

    Indicators and signal remain derived from closed candles. The old candle's
    OHLC range is cleared because its extremes may have occurred before entry;
    tick-level stop/target checks are handled separately by process_tick().
    """
    if not isinstance(technical, dict):
        raise ValueError("technical snapshot must be a dictionary")
    price = _positive(live_price, "live price")
    snapshot = dict(technical)
    # Preserve the closed-candle close used by indicators and entry validation.
    # The live trade price is kept separately for execution and position marking.
    signal_price = technical.get("signal_price", technical.get("price"))
    snapshot["signal_price"] = _positive(signal_price, "closed-candle signal price")
    snapshot["price"] = price
    snapshot["candle_open"] = price
    snapshot["candle_high"] = price
    snapshot["candle_low"] = price
    return snapshot


def rank_signal(technical):
    """Return a deterministic quality score, or None when there is no setup."""
    if not isinstance(technical, dict):
        return None
    signal = technical.get("signal")
    if signal not in ("BULLISH", "BEARISH"):
        return None
    # A setup is eligible only when it carries the minimum closed-candle
    # provenance produced by analyze_klines. Hand-built/stale indicator
    # dictionaries must not be enough to open even a paper position.
    closed_candles = technical.get("closed_candles")
    if type(closed_candles) is not int or closed_candles < 23:
        return None
    timeframe = technical.get("timeframe_analysis")
    if (not isinstance(timeframe, dict)
            or timeframe.get("ready") is not True
            or timeframe.get("agreement") is not True
            or timeframe.get("direction") != signal
            or timeframe.get("required_minutes") != list(TRADE_TIMEFRAMES_MINUTES)):
        return None
    timeframe_counts = timeframe.get("closed_candles")
    minimum_counts = {"1": 23, "5": 3, "15": 0}
    if (not isinstance(timeframe_counts, dict)
            or any(type(timeframe_counts.get(key)) is not int
                   or timeframe_counts.get(key) < minimum
                   for key, minimum in minimum_counts.items())):
        return None
    timeframe_signals = timeframe.get("signals")
    fifteen_mature = timeframe.get("15m_confirmation_ready") is True
    if (not isinstance(timeframe_signals, dict)
            or timeframe_signals.get("5") != signal
            or timeframe.get("entry_trigger") is not True
            or timeframe.get("entry_trigger_direction") != signal
            or timeframe_signals.get("1") not in ("BULLISH", "BEARISH", "NEUTRAL")):
        return None
    # A mature 15m trend is a safety veto only when it clearly opposes 5m.
    # Immature or neutral 15m data must not impose an extra warm-up delay.
    if (fifteen_mature
            and timeframe_signals.get("15") in ("BULLISH", "BEARISH")
            and timeframe_signals.get("15") != signal):
        return None
    candle_open_time = technical.get("candle_open_time")
    if (isinstance(candle_open_time, bool) or
            not isinstance(candle_open_time, int) or candle_open_time <= 0):
        return None
    symbol = str(technical.get("symbol", "")).strip()
    normalized_symbol = symbol.upper()
    if not re.fullmatch(r"[A-Z0-9]+_?USDT", normalized_symbol):
        return None
    try:
        price = _positive(technical["price"], "price")
        signal_price = _positive(technical.get("signal_price", technical["price"]),
                                 "closed-candle signal price")
        sma10 = _positive(technical["sma10"], "sma10")
        sma20 = _positive(technical["sma20"], "sma20")
        if isinstance(technical["rsi14"], bool):
            return None
        rsi = float(technical["rsi14"])
        signal_atr = _positive(technical["atr14"], "1m atr14")
        risk_ranges = timeframe.get("risk_range_by_timeframe")
        if not isinstance(risk_ranges, dict):
            return None
        risk_range = _positive(risk_ranges.get("5"), "5m recent true range")
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(rsi) or not 0 <= rsi <= 100:
        return None
    volatility_pct = signal_atr / price * 100.0
    if not math.isfinite(volatility_pct) or volatility_pct > 2.0:
        return None
    # Higher timeframes determine direction. The 1m candle is only an
    # entry trigger: close beyond SMA10 plus non-extreme RSI confirmation.
    if signal == "BULLISH" and not (signal_price > sma10 and 50 < rsi < 70):
        return None
    if signal == "BEARISH" and not (signal_price < sma10 and 30 < rsi < 50):
        return None
    trend_strength = abs(sma10 - sma20) / price * 100.0
    momentum_strength = abs(rsi - 50.0) / 18.0
    score = trend_strength * 10.0 + momentum_strength - volatility_pct * 0.5
    if not math.isfinite(score):
        return None
    return {"symbol": normalized_symbol, "side": signal,
            "price": price, "risk_range": risk_range, "signal_atr": signal_atr, "rsi": rsi,
            "candle_open_time": candle_open_time,
            "volatility_pct": volatility_pct, "score": score}


def diagnose_signal(technical):
    """Explain why a technical candidate is or is not eligible for paper entry."""
    if not isinstance(technical, dict):
        return "داده تحلیل نامعتبر است"
    signal = technical.get("signal")
    if signal == "NEUTRAL":
        timeframe = technical.get("timeframe_analysis")
        if not isinstance(timeframe, dict) or timeframe.get("ready") is not True:
            return "در انتظار حداقل ۲۳ کندل یک‌دقیقه‌ای و ۳ کندل پنج‌دقیقه‌ای معتبر هستیم"
        timeframe_counts = timeframe.get("closed_candles")
        timeframe_signals = timeframe.get("signals")
        fifteen_count = (
            timeframe_counts.get("15") if isinstance(timeframe_counts, dict) else 0
        )
        if (type(fifteen_count) is int and fifteen_count >= 2
                and isinstance(timeframe_signals, dict)
                and timeframe_signals.get("15") in ("BULLISH", "BEARISH")
                and timeframe_signals.get("5") in ("BULLISH", "BEARISH")
                and timeframe_signals.get("15") != timeframe_signals.get("5")):
            return "روند ۱۵ دقیقه با روند ۵ دقیقه مخالف است؛ ورود برای حفظ ایمنی مسدود است"
        if timeframe.get("agreement") is not True:
            return "جهت روند پنج‌دقیقه‌ای هنوز مشخص یا معتبر نیست؛ ورود مسدود است"
        if timeframe.get("entry_trigger") is not True:
            return "روند پنج‌دقیقه‌ای مشخص است؛ منتظر ماشهٔ ورود یک‌دقیقه‌ای هستیم"
        return "سیگنال خنثی است؛ شرایط ورود هنوز کامل نیست"
    if signal not in ("BULLISH", "BEARISH"):
        return "جهت سیگنال قابل‌شناسایی نیست"
    count = technical.get("closed_candles")
    if type(count) is not int or count < 23:
        return "داده کافی نیست: حداقل ۲۳ کندل بسته‌شده لازم است"
    timeframe = technical.get("timeframe_analysis")
    if (not isinstance(timeframe, dict) or timeframe.get("ready") is not True):
        return "تاریخچهٔ کامل ۱، ۵ و ۱۵ دقیقه آماده نیست؛ ورود مسدود است"
    if timeframe.get("required_minutes") != list(TRADE_TIMEFRAMES_MINUTES):
        return "فهرست تایم‌فریم‌های لازم معتبر نیست؛ ورود مسدود است"
    timeframe_counts = timeframe.get("closed_candles")
    if (not isinstance(timeframe_counts, dict)
            or any(type(timeframe_counts.get(key)) is not int
                   or timeframe_counts.get(key) < minimum
                   for key, minimum in {"1": 23, "5": 3, "15": 0}.items())):
        return "حداقل دادهٔ لازم: ۲۳ کندل یک‌دقیقه‌ای و ۳ کندل پنج‌دقیقه‌ای؛ ورود مسدود است"
    if (timeframe.get("agreement") is not True
            or timeframe.get("direction") != signal):
        return "جهت روند پنج‌دقیقه‌ای معتبر نیست؛ ورود مسدود است"
    timeframe_signals = timeframe.get("signals")
    fifteen_mature = timeframe.get("15m_confirmation_ready") is True
    if (not isinstance(timeframe_signals, dict)
            or timeframe_signals.get("5") != signal):
        return "جهت پنج‌دقیقه‌ای با سیگنال ورود هم‌خوان نیست؛ ورود مسدود است"
    if (fifteen_mature
            and timeframe_signals.get("15") in ("BULLISH", "BEARISH")
            and timeframe_signals.get("15") != signal):
        return "روند پانزده‌دقیقه‌ای به‌طور معتبر مخالف است؛ ورود مسدود است"
    if (timeframe.get("entry_trigger") is not True
            or timeframe.get("entry_trigger_direction") != signal):
        return "روند پنج‌دقیقه‌ای تأیید شده، اما ماشهٔ ورود یک‌دقیقه‌ای هنوز فعال نیست"
    if timeframe_signals.get("1") not in ("BULLISH", "BEARISH", "NEUTRAL"):
        return "وضعیت دادهٔ یک‌دقیقه‌ای معتبر نیست؛ ورود مسدود است"
    risk_ranges = timeframe.get("risk_range_by_timeframe")
    try:
        _positive(risk_ranges.get("5") if isinstance(risk_ranges, dict) else None,
                  "5m recent true range")
    except (TypeError, ValueError, OverflowError):
        return "دامنهٔ نوسان دو کندل اخیر پنج‌دقیقه‌ای برای حد ضرر معتبر نیست؛ ورود مسدود است"
    candle_open_time = technical.get("candle_open_time")
    if (isinstance(candle_open_time, bool) or
            not isinstance(candle_open_time, int) or candle_open_time <= 0):
        return "زمان بازشدن کندل معتبر نیست؛ ورود مسدود شد"
    symbol = str(technical.get("symbol", "")).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]+_?USDT", symbol):
        return "نماد معاملاتی نامعتبر است"
    try:
        price = _positive(technical.get("signal_price", technical["price"]),
                             "closed-candle signal price")
        sma10 = _positive(technical["sma10"], "sma10")
        sma20 = _positive(technical["sma20"], "sma20")
        rsi = float(technical["rsi14"])
        atr = _positive(technical["atr14"], "atr14")
    except (KeyError, TypeError, ValueError, OverflowError):
        return "یکی از شاخص‌های قیمت، میانگین، RSI یا ATR نامعتبر است"
    if not math.isfinite(rsi) or not 0 <= rsi <= 100:
        return "مقدار RSI نامعتبر است"
    volatility = atr / price * 100.0
    if not math.isfinite(volatility) or volatility > 2.0:
        return "نوسان بیش از حد مجاز ۲٪ است"
    if signal == "BULLISH":
        if not price > sma10:
            return "ورود خرید رد شد: بسته‌شدن کندل یک‌دقیقه‌ای باید بالاتر از SMA10 باشد"
        if not 50 < rsi < 70:
            return "ورود خرید رد شد: RSI باید بیشتر از ۵۰ و کمتر از ۷۰ باشد"
    else:
        if not price < sma10:
            return "ورود فروش رد شد: بسته‌شدن کندل یک‌دقیقه‌ای باید پایین‌تر از SMA10 باشد"
        if not 30 < rsi < 50:
            return "ورود فروش رد شد: RSI باید بیشتر از ۳۰ و کمتر از ۵۰ باشد"
    return "شرایط سیگنال تأیید شده؛ ورود آزمایشی مجاز است"


class PaperTradingEngine:
    """One-position paper trader with fixed fractional risk and no live orders."""

    def __init__(self, capital=8.0, risk_percent=0.5, max_leverage=3,
                 fee_rate=0.0005, slippage_rate=0.0002,
                 max_loss_percent=3.0, daily_loss_percent=1.0):
        self.initial_capital = _positive(capital, "capital")
        self.cash = self.initial_capital
        self.risk_percent = float(risk_percent)
        if not 0 < self.risk_percent <= 0.5:
            raise ValueError("paper risk must be above 0 and at most 0.5 percent")
        leverage_value = _positive(max_leverage, "max_leverage")
        if not leverage_value.is_integer() or not 1 <= leverage_value <= 3:
            raise ValueError("max leverage must be an integer between 1 and 3")
        self.max_leverage = int(leverage_value)
        self.fee_rate = _positive(fee_rate, "fee_rate")
        if self.fee_rate > 0.05:
            raise ValueError("fee rate is unrealistically high; maximum is 5 percent")
        self.slippage_rate = float(slippage_rate)
        if not 0 <= self.slippage_rate <= 0.01:
            raise ValueError("invalid slippage")
        self.max_loss_percent = _positive(max_loss_percent, "max_loss_percent")
        if self.max_loss_percent > 25:
            raise ValueError("max loss must be above 0 and at most 25 percent")
        self.daily_loss_percent = _positive(daily_loss_percent, "daily_loss_percent")
        if self.daily_loss_percent > 1.0:
            raise ValueError("daily loss limit must be above 0 and at most 1 percent")
        self.daily_loss_date = _utc_date_key()
        self.daily_start_equity = self.initial_capital
        self.position = None
        # Persist the last candle on which an entry was opened. Repeated
        # 15-second scans must not reopen after a stop/target within that candle.
        self.last_entry_candle = None
        self.closed_trades = []
        self.scans = 0
        self._lock = threading.RLock()
        self.halted = False
        self.halt_reason = None
        self.halt_detail = None

    def export_state(self):
        """Return a JSON-safe snapshot suitable for atomic local persistence."""
        with self._lock:
            return {
                "schema_version": 4,
                "initial_capital": self.initial_capital,
                "cash": self.cash,
                "risk_percent": self.risk_percent,
                "max_leverage": self.max_leverage,
                "fee_rate": self.fee_rate,
                "slippage_rate": self.slippage_rate,
                "max_loss_percent": self.max_loss_percent,
                "daily_loss_percent": self.daily_loss_percent,
                "daily_loss_date": self.daily_loss_date,
                "daily_start_equity": self.daily_start_equity,
                "position": dict(self.position) if self.position else None,
                "last_entry_candle": (dict(self.last_entry_candle)
                                      if self.last_entry_candle else None),
                "closed_trades": [dict(item) for item in self.closed_trades],
                "scans": self.scans,
                "halted": self.halted,
                "halt_reason": self.halt_reason,
                "halt_detail": self.halt_detail,
            }

    @classmethod
    def restore_state(cls, state):
        """Restore a strictly validated snapshot; malformed state fails closed."""
        common = {
            "schema_version", "initial_capital", "cash", "risk_percent",
            "max_leverage", "fee_rate", "slippage_rate", "max_loss_percent",
            "position", "closed_trades", "scans", "halted", "halt_reason",
        }
        if not isinstance(state, dict):
            raise ValueError(
                "paper-engine state container is invalid (expected JSON object)"
            )
        version_value = state.get("schema_version")
        if type(version_value) is not int:
            value_type = type(version_value).__name__
            if "schema_version" not in state:
                reason = "schema_version is missing"
            else:
                reason = "schema_version has invalid type {}".format(value_type)
            raise ValueError("paper-engine state schema is invalid: " + reason)
        version = version_value
        if version == 1:
            expected = common
        elif version == 2:
            expected = common | {"last_entry_candle"}
        elif version == 3:
            expected = common | {"last_entry_candle", "halt_detail"}
        elif version == 4:
            expected = common | {
                "last_entry_candle", "halt_detail", "daily_loss_percent",
                "daily_loss_date", "daily_start_equity",
            }
            # A pre-daily-risk v4 snapshot was briefly written with this same
            # version number. Accept only that exact legacy shape: all three
            # daily-risk fields absent and no other missing/extra fields.
            legacy_daily_fields = {
                "daily_loss_percent", "daily_loss_date", "daily_start_equity",
            }
            legacy_v4_daily = set(state) == expected - legacy_daily_fields
        else:
            raise ValueError(
                "unsupported paper-engine schema_version {}; supported versions: 1-4"
                .format(version)
            )
        actual = set(state)
        if actual != expected and not (
                version == 4 and legacy_v4_daily
        ):
            missing = sorted(expected - actual)
            unexpected = sorted(actual - expected)
            # Report only field names, never persisted values, balances, or positions.
            def describe_fields(fields):
                shown = [str(name)[:40] for name in fields[:8]]
                suffix = " (+{} more)".format(len(fields) - 8) if len(fields) > 8 else ""
                return ", ".join(shown) + suffix if shown else "none"
            raise ValueError(
                "paper-engine schema fields mismatch; missing=[{}]; unexpected=[{}]"
                .format(describe_fields(missing), describe_fields(unexpected))
            )

        engine = cls(
            capital=state["initial_capital"],
            risk_percent=state["risk_percent"],
            max_leverage=state["max_leverage"],
            fee_rate=state["fee_rate"],
            slippage_rate=state["slippage_rate"],
            max_loss_percent=state["max_loss_percent"],
            daily_loss_percent=(
                state["daily_loss_percent"]
                if version >= 4 and not legacy_v4_daily else 1.0
            ),
        )

        def finite(value, name, allow_zero=False, allow_negative=False):
            if isinstance(value, bool):
                raise ValueError("{} is invalid".format(name))
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("{} is invalid".format(name))
            if not math.isfinite(number):
                raise ValueError("{} is invalid".format(name))
            if not allow_negative and (number < 0 if allow_zero else number <= 0):
                raise ValueError("{} is invalid".format(name))
            return number

        engine.cash = finite(state["cash"], "cash", allow_zero=True)
        scans = state["scans"]
        if type(scans) is not int or scans < 0:
            raise ValueError("paper-engine scan count is invalid")
        engine.scans = scans
        if type(state["halted"]) is not bool:
            raise ValueError("paper-engine halt flag is invalid")
        engine.halted = state["halted"]
        reason = state["halt_reason"]
        if ((engine.halted and (not isinstance(reason, str) or not reason.strip()))
                or (not engine.halted and reason is not None)):
            raise ValueError("paper-engine halt metadata is inconsistent")
        engine.halt_reason = reason
        detail = state.get("halt_detail") if version >= 3 else None
        if version < 3 and engine.halted:
            # Upgrade legacy halted snapshots without discarding their original
            # halt reason; schema v3 requires a durable diagnostic detail.
            detail = "legacy persisted halt; original reason: {}".format(reason)
        if (version >= 3 and engine.halted and (
                not isinstance(detail, str) or not detail.strip()
        )):
            raise ValueError("paper-engine halt detail is missing")
        if (detail is not None and (
                not engine.halted or not isinstance(detail, str)
                or len(detail) > 240 or not detail.strip()
        )):
            raise ValueError("paper-engine halt detail is invalid")
        engine.halt_detail = detail

        last_entry = state.get("last_entry_candle")
        if last_entry is not None:
            if (not isinstance(last_entry, dict)
                    or set(last_entry) != {"symbol", "open_time"}
                    or not isinstance(last_entry["symbol"], str)
                    or not re.fullmatch(r"[A-Z0-9]+_?USDT", last_entry["symbol"])
                    or isinstance(last_entry["open_time"], bool)
                    or not isinstance(last_entry["open_time"], int)
                    or last_entry["open_time"] <= 0):
                raise ValueError("paper-engine last-entry candle is invalid")
            engine.last_entry_candle = dict(last_entry)

        position = state["position"]
        if position is not None:
            required = {
                "symbol", "side", "entry", "last_price", "stop", "target",
                "quantity", "notional", "leverage", "risk_budget",
                "risk_limit", "fees_entry", "score",
            }
            trailing_fields = {"atr", "trailing_active", "best_price"}
            audit_fields = {"entry_time_utc"}
            excursion_fields = {
                "max_favorable_price", "max_adverse_price",
                "initial_stop_distance",
            }
            accepted_shapes = (
                required,
                required | trailing_fields,
                required | audit_fields,
                required | trailing_fields | audit_fields,
                required | excursion_fields,
                required | trailing_fields | excursion_fields,
                required | audit_fields | excursion_fields,
                required | trailing_fields | audit_fields | excursion_fields,
            )
            if not isinstance(position, dict) or set(position) not in accepted_shapes:
                raise ValueError("paper-engine position is malformed")
            position = dict(position)
            if not trailing_fields.issubset(position):
                position.update({
                    "atr": abs(position["target"] - position["entry"]) / 3.0,
                    "trailing_active": False,
                    "best_price": position["last_price"],
                })
            position.setdefault("entry_time_utc", None)
            # Older persisted positions have no excursion history; start their
            # diagnostic extrema at entry and preserve the original stop width.
            position.setdefault("max_favorable_price", position["entry"])
            position.setdefault("max_adverse_price", position["entry"])
            position.setdefault(
                "initial_stop_distance",
                abs(position["entry"] - position["stop"]),
            )
            _parse_utc_timestamp(
                position["entry_time_utc"], "position entry timestamp"
            )
            if type(position["trailing_active"]) is not bool:
                raise ValueError("paper-engine trailing state is invalid")
            if (not isinstance(position["symbol"], str)
                    or not re.fullmatch(r"[A-Z0-9]+_?USDT", position["symbol"])
                    or position["side"] not in ("BULLISH", "BEARISH")):
                raise ValueError("paper-engine position identity is invalid")
            for name in ("entry", "last_price", "stop", "target", "quantity",
                         "notional", "risk_budget", "risk_limit", "fees_entry",
                         "atr", "best_price", "max_favorable_price",
                         "max_adverse_price", "initial_stop_distance"):
                finite(position[name], "position " + name,
                       allow_zero=(name in ("risk_budget", "risk_limit", "fees_entry")))
            finite(position["score"], "position score", allow_negative=True)
            # Legacy trailing stops can sit exactly at entry, so the inferred
            # historical stop width may legitimately be zero.
            finite(position["initial_stop_distance"],
                   "position initial_stop_distance", allow_zero=True)
            leverage = position["leverage"]
            if type(leverage) is not int or not 1 <= leverage <= engine.max_leverage:
                raise ValueError("paper-engine position leverage is invalid")
            if position["side"] == "BULLISH":
                if position["trailing_active"]:
                    valid_protection = (
                        position["entry"] < position["stop"] < position["best_price"]
                        and position["target"] < position["best_price"]
                    )
                else:
                    valid_protection = position["stop"] < position["entry"] < position["target"]
            else:
                if position["trailing_active"]:
                    valid_protection = (
                        position["best_price"] < position["stop"] < position["entry"]
                        and position["best_price"] < position["target"]
                    )
                else:
                    valid_protection = position["target"] < position["entry"] < position["stop"]
            if not valid_protection:
                raise ValueError("paper-engine position protection is invalid")
            # Cross-check persisted accounting fields instead of trusting
            # individually finite numbers that may describe an impossible position.
            expected_notional = position["entry"] * position["quantity"]
            tolerance = max(1e-9, abs(expected_notional) * 1e-8)
            if abs(position["notional"] - expected_notional) > tolerance:
                raise ValueError("paper-engine position notional is inconsistent")
            expected_entry_fee = position["notional"] * engine.fee_rate
            if abs(position["fees_entry"] - expected_entry_fee) > max(
                    1e-9, abs(expected_entry_fee) * 1e-8):
                raise ValueError("paper-engine entry fee is inconsistent")
            if position["notional"] / leverage > engine.cash + tolerance:
                raise ValueError("paper-engine position exceeds available margin")
            if position["risk_budget"] > position["risk_limit"] + max(
                    1e-9, abs(position["risk_limit"]) * 1e-8):
                raise ValueError("paper-engine position exceeds its risk budget")
            engine.position = dict(position)

        trades = state["closed_trades"]
        if not isinstance(trades, list) or len(trades) > 10000:
            raise ValueError("paper-engine trade history is invalid")
        for trade in trades:
            if not isinstance(trade, dict):
                raise ValueError("paper-engine trade record is invalid")
            for name in ("entry", "exit", "quantity", "net_pnl"):
                if name not in trade:
                    raise ValueError("paper-engine trade record is incomplete")
                finite(trade[name], "trade " + name, allow_zero=(name == "net_pnl"), allow_negative=(name == "net_pnl"))
            if (trade.get("side") not in ("BULLISH", "BEARISH")
                    or not isinstance(trade.get("symbol"), str)
                    or not isinstance(trade.get("reason"), str)):
                raise ValueError("paper-engine trade metadata is invalid")
        engine.closed_trades = [dict(item) for item in trades]
        if version >= 4 and not legacy_v4_daily:
            daily_date = state["daily_loss_date"]
            engine.daily_loss_date = _utc_date_key(daily_date)
            if engine.daily_loss_date != daily_date:
                raise ValueError("paper-engine daily loss date is invalid")
            engine.daily_start_equity = finite(
                state["daily_start_equity"], "daily start equity"
            )
        else:
            # One-time conservative migration: begin tracking from the recovered
            # equity today, then persist this anchor so subsequent restarts cannot reset it.
            engine.daily_loss_date = _utc_date_key()
            engine.daily_start_equity = _positive(engine.equity, "recovered daily equity")
        if engine.halted and engine.position is not None:
            raise ValueError("halted paper engine cannot retain an open position")
        return engine

    def _refresh_daily_period(self, now=None):
        """Roll the UTC daily baseline once, preserving it across process restarts."""
        current_date = _utc_date_key(now)
        if current_date != self.daily_loss_date:
            self.daily_loss_date = current_date
            self.daily_start_equity = _positive(self.equity, "daily starting equity")

    @property
    def daily_loss_floor(self):
        return self.daily_start_equity * (1.0 - self.daily_loss_percent / 100.0)

    @property
    def equity(self):
        if not self.position:
            return self.cash
        p = self.position
        mark = p["last_price"]
        # Equity estimates liquidation at the same adverse slippage used by
        # _close(), so open-position drawdown is never understated.
        exit_price = mark * (1 - self.slippage_rate if p["side"] == "BULLISH"
                             else 1 + self.slippage_rate)
        raw = ((exit_price - p["entry"]) * p["quantity"] *
               (1 if p["side"] == "BULLISH" else -1))
        exit_fee = exit_price * p["quantity"] * self.fee_rate
        return self.cash + raw - exit_fee

    def _close(self, price, reason):
        p = self.position
        exit_trigger_price = _positive(price, "exit trigger price")
        exit_price = exit_trigger_price * (
            1 - self.slippage_rate if p["side"] == "BULLISH"
            else 1 + self.slippage_rate
        )
        gross = ((exit_price - p["entry"]) * p["quantity"] *
                 (1 if p["side"] == "BULLISH" else -1))
        exit_fee = exit_price * p["quantity"] * self.fee_rate
        net = gross - exit_fee
        self.cash += net
        closed_at = _utc_timestamp()
        opened_at = _parse_utc_timestamp(
            p.get("entry_time_utc"), "position entry timestamp"
        )
        closed_at_parsed = _parse_utc_timestamp(closed_at, "trade close timestamp")
        duration = (
            (closed_at_parsed - opened_at).total_seconds()
            if opened_at is not None else None
        )
        if duration is not None and duration < 0:
            duration = None
        trade = dict(p)
        max_favorable = _positive(
            p.get("max_favorable_price", p["entry"]), "maximum favorable price"
        )
        max_adverse = _positive(
            p.get("max_adverse_price", p["entry"]), "maximum adverse price"
        )
        if p["side"] == "BULLISH":
            mfe_percent = max(0.0, (max_favorable - p["entry"]) / p["entry"] * 100.0)
            mae_percent = max(0.0, (p["entry"] - max_adverse) / p["entry"] * 100.0)
        else:
            mfe_percent = max(0.0, (p["entry"] - max_favorable) / p["entry"] * 100.0)
            mae_percent = max(0.0, (max_adverse - p["entry"]) / p["entry"] * 100.0)
        trade.update({
            "max_favorable_price": max_favorable,
            "max_adverse_price": max_adverse,
            "mfe_percent": mfe_percent,
            "mae_percent": mae_percent,
            "initial_stop_distance": float(p.get("initial_stop_distance",
                                                  abs(p["entry"] - p["stop"]))),
            "initial_stop_distance_percent": (
                float(p.get("initial_stop_distance", abs(p["entry"] - p["stop"])))
                / p["entry"] * 100.0
            ),
            "exit": exit_price,
            "exit_trigger_price": exit_trigger_price,
            "closed_at_utc": closed_at,
            "duration_seconds": duration,
            "gross_pnl": gross,
            "fees_exit": exit_fee,
            "net_pnl": gross - p["fees_entry"] - exit_fee,
            "reason": reason,
        })
        self.closed_trades.append(trade)
        self.position = None
        return {"event": "CLOSED", "trade": trade}

    def process_scan(self, candidates, now=None):
        """Thread-safe scan; serializes against the emergency stop."""
        with self._lock:
            return self._process_scan(candidates, now=now)

    def rearm_after_operator_stop(self):
        """Re-arm only a manually stopped engine after its simulated position is closed."""
        with self._lock:
            if not self.halted:
                raise RuntimeError("paper engine is not halted")
            if self.halt_reason != "EMERGENCY_STOP":
                raise RuntimeError("only an explicit operator emergency stop can be re-armed")
            if self.position is not None:
                raise RuntimeError("open paper position must be closed before re-arming")
            self._refresh_daily_period()
            if self.cash <= self.daily_loss_floor:
                self.halt_reason = "DAILY_MAX_LOSS"
                self.halt_detail = "UTC daily paper loss limit remains active"
                raise RuntimeError("maximum UTC daily paper loss limit remains active")
            loss_floor = self.initial_capital * (1.0 - self.max_loss_percent / 100.0)
            if self.cash <= loss_floor:
                self.halt_reason = "MAX_LOSS"
                self.halt_detail = "cumulative paper loss limit remains active"
                raise RuntimeError("maximum cumulative paper loss limit remains active")
            self.halted = False
            self.halt_reason = None
            self.halt_detail = None
            return {"halted": False, "rearmed": True,
                    "live_order_submitted": False}

    def rearm_after_data_gap(self):
        """Re-arm a DATA_GAP halt only after fresh continuous history is rebuilt."""
        with self._lock:
            if not self.halted or self.halt_reason != "DATA_GAP":
                raise RuntimeError("only a DATA_GAP halt can use market-history recovery")
            if self.position is not None:
                raise RuntimeError("open paper position must be closed before data-gap recovery")
            self._refresh_daily_period()
            if self.cash <= self.daily_loss_floor:
                self.halt_reason = "DAILY_MAX_LOSS"
                self.halt_detail = "UTC daily paper loss limit remains active"
                raise RuntimeError("maximum UTC daily paper loss limit remains active")
            loss_floor = self.initial_capital * (1.0 - self.max_loss_percent / 100.0)
            if self.cash <= loss_floor:
                self.halt_reason = "MAX_LOSS"
                self.halt_detail = "cumulative paper loss limit remains active"
                raise RuntimeError("maximum cumulative paper loss limit remains active")
            self.halted = False
            self.halt_reason = None
            self.halt_detail = None
            return {"halted": False, "rearmed": True,
                    "recovery": "fresh_continuous_market_history",
                    "live_order_submitted": False}
    def daily_reset_available(self, now=None):
        """Return whether a daily-loss halt may be re-armed on a later UTC day."""
        with self._lock:
            return bool(
                self.halted
                and self.halt_reason == "DAILY_MAX_LOSS"
                and self.position is None
                and _utc_date_key(now) > self.daily_loss_date
            )

    def rearm_after_daily_reset(self, now=None):
        """Re-arm a daily-loss halt only after UTC midnight and cumulative-risk checks."""
        with self._lock:
            if not self.halted:
                raise RuntimeError("paper engine is not halted")
            if self.halt_reason != "DAILY_MAX_LOSS":
                raise RuntimeError("only a daily-loss halt can use the UTC daily reset")
            if self.position is not None:
                raise RuntimeError("open paper position must be closed before re-arming")
            current_date = _utc_date_key(now)
            if current_date <= self.daily_loss_date:
                raise RuntimeError("UTC daily paper loss limit remains active until the next UTC day")
            self._refresh_daily_period(now)
            loss_floor = self.initial_capital * (1.0 - self.max_loss_percent / 100.0)
            if self.cash <= loss_floor:
                self.halt_reason = "MAX_LOSS"
                self.halt_detail = "cumulative paper loss limit remains active"
                raise RuntimeError("maximum cumulative paper loss limit remains active")
            self.halted = False
            self.halt_reason = None
            self.halt_detail = None
            return {
                "halted": False,
                "rearmed": True,
                "daily_period_reset": True,
                "daily_loss_date": self.daily_loss_date,
                "live_order_submitted": False,
            }

    def emergency_close(self, detail=None):
        """Close any simulated position and persist a short, non-secret stop diagnostic."""
        with self._lock:
            self.halted = True
            self.halt_reason = "EMERGENCY_STOP"
            if detail is None:
                detail = "operator requested emergency stop"
            self.halt_detail = " ".join(str(detail).split())[:240] or "unspecified emergency stop"
            if self.position is None:
                return {"event": "STOPPED", "trade": None}
            return self._close(self.position["last_price"], "EMERGENCY_STOP")

    def halt_for_data_gap(self, symbol, price):
        """Flatten and permanently halt an open paper position after missing market data.

        A reconnect tick cannot reveal whether the stop or target was crossed
        while the stream was unavailable. Closing at the first fresh price is
        deliberately conservative; the ambiguous interval must never be
        silently treated as if no protective level was crossed.
        """
        with self._lock:
            if self.halted or self.position is None:
                return None
            if not isinstance(symbol, str) or symbol.upper() != self.position["symbol"]:
                return None
            latest = _positive(price, "reconnect tick price")
            p = self.position
            p["last_price"] = latest
            # Include the first fresh reconnect mark in excursion diagnostics.
            if p["side"] == "BULLISH":
                p["max_favorable_price"] = max(
                    _positive(p.get("max_favorable_price", p["entry"]), "max favorable price"),
                    latest,
                )
                p["max_adverse_price"] = min(
                    _positive(p.get("max_adverse_price", p["entry"]), "max adverse price"),
                    latest,
                )
            else:
                p["max_favorable_price"] = min(
                    _positive(p.get("max_favorable_price", p["entry"]), "max favorable price"),
                    latest,
                )
                p["max_adverse_price"] = max(
                    _positive(p.get("max_adverse_price", p["entry"]), "max adverse price"),
                    latest,
                )
            self.halted = True
            self.halt_reason = "DATA_GAP"
            self.halt_detail = (
                "market data gap; position flattened at first fresh reconnect tick"
            )
            closed = self._close(latest, "DATA_GAP")
            return {
                "event": closed["event"],
                "trade": closed["trade"],
                "halted": True,
                "halt_reason": self.halt_reason,
                "cash": self.cash,
                "equity": self.equity,
            }

    def _activate_trailing(self, position, favourable_price):
        """Activate trailing only after costs can be covered at the protected floor."""
        entry = position["entry"]
        quantity = position["quantity"]
        if position["side"] == "BULLISH":
            floor = (entry + position["fees_entry"] / quantity) / (
                (1.0 - self.slippage_rate) * (1.0 - self.fee_rate)
            )
            if favourable_price <= floor:
                return False
        else:
            ceiling = (entry - position["fees_entry"] / quantity) / (
                (1.0 + self.slippage_rate) * (1.0 + self.fee_rate)
            )
            if favourable_price >= ceiling:
                return False
        position["trailing_active"] = True
        position["best_price"] = favourable_price
        self._ratchet_trailing_stop(position)
        return True

    def _ratchet_trailing_stop(self, position):
        """Move protection only in the profitable direction; never loosen it."""
        entry = position["entry"]
        quantity = position["quantity"]
        atr = position["atr"]
        if position["side"] == "BULLISH":
            floor = (entry + position["fees_entry"] / quantity) / (
                (1.0 - self.slippage_rate) * (1.0 - self.fee_rate)
            )
            position["stop"] = max(position["stop"], floor,
                                   position["best_price"] - atr)
        else:
            ceiling = (entry - position["fees_entry"] / quantity) / (
                (1.0 + self.slippage_rate) * (1.0 + self.fee_rate)
            )
            position["stop"] = min(position["stop"], ceiling,
                                   position["best_price"] + atr)

    def process_tick(self, symbol, price, now=None):
        """Reconcile an open paper position and both loss limits on every valid tick."""
        with self._lock:
            if self.halted or self.position is None:
                return None
            if not isinstance(symbol, str) or symbol.upper() != self.position["symbol"]:
                return None
            latest = _positive(price, "tick price")
            p = self.position
            p["last_price"] = latest
            # Preserve the full price excursion from entry for post-trade
            # diagnosis. These are observational only; they never alter exits.
            if p["side"] == "BULLISH":
                p["max_favorable_price"] = max(
                    _positive(p.get("max_favorable_price", p["entry"]), "max favorable price"),
                    latest,
                )
                p["max_adverse_price"] = min(
                    _positive(p.get("max_adverse_price", p["entry"]), "max adverse price"),
                    latest,
                )
            else:
                p["max_favorable_price"] = min(
                    _positive(p.get("max_favorable_price", p["entry"]), "max favorable price"),
                    latest,
                )
                p["max_adverse_price"] = max(
                    _positive(p.get("max_adverse_price", p["entry"]), "max adverse price"),
                    latest,
                )
            event = None
            if p["side"] == "BULLISH":
                if latest <= p["stop"]:
                    event = self._close(min(p["stop"], latest),
                                        "TRAILING_STOP_TICK" if p.get("trailing_active") else "STOP_TICK")
                elif p.get("trailing_active"):
                    p["best_price"] = max(p["best_price"], latest)
                    self._ratchet_trailing_stop(p)
                elif latest >= p["target"]:
                    self._activate_trailing(p, latest)
            else:
                if latest >= p["stop"]:
                    event = self._close(max(p["stop"], latest),
                                        "TRAILING_STOP_TICK" if p.get("trailing_active") else "STOP_TICK")
                elif p.get("trailing_active"):
                    p["best_price"] = min(p["best_price"], latest)
                    self._ratchet_trailing_stop(p)
                elif latest <= p["target"]:
                    self._activate_trailing(p, latest)

            self._refresh_daily_period(now)
            cumulative_floor = self.initial_capital * (
                1.0 - self.max_loss_percent / 100.0
            )
            current_equity = self.equity
            if current_equity <= cumulative_floor:
                if self.position is not None:
                    event = self._close(latest, "MAX_LOSS")
                self.halted = True
                self.halt_reason = "MAX_LOSS"
                self.halt_detail = "cumulative paper loss limit reached during tick reconciliation"
            elif current_equity <= self.daily_loss_floor:
                if self.position is not None:
                    event = self._close(latest, "DAILY_MAX_LOSS")
                self.halted = True
                self.halt_reason = "DAILY_MAX_LOSS"
                self.halt_detail = "UTC daily paper loss limit reached during tick reconciliation"
            if event is None and not self.halted:
                return None
            return {
                "event": event["event"] if event else "STOPPED",
                "trade": event["trade"] if event else None,
                "halted": self.halted,
                "halt_reason": self.halt_reason,
                "cash": self.cash,
                "equity": self.equity,
            }

    def _process_scan(self, candidates, now=None):
        """Update the open position and optionally enter the best valid setup."""
        if self.halted:
            return {"events": [], "candidates": [], "equity": self.equity,
                    "cash": self.cash, "open_position": None,
                    "closed_trades": len(self.closed_trades), "halted": True,
                    "halt_reason": self.halt_reason}
        self.scans += 1
        events = []
        if not isinstance(candidates, (list, tuple)):
            candidates = []
        valid = [x for x in (rank_signal(c) for c in candidates) if x]
        valid.sort(key=lambda x: x["score"], reverse=True)

        closed_this_scan = False
        if self.position:
            p = self.position
            # Mark the open position using its latest candle close even if its
            # current technical signal has turned neutral or reversed.
            mark = next((c for c in candidates
                         if isinstance(c, dict) and c.get("symbol") == p["symbol"]), None)
            if mark:
                try:
                    latest = _positive(mark.get("price"), "mark price")
                    p["last_price"] = latest
                except (TypeError, ValueError, OverflowError):
                    pass
            current = p["last_price"]
            # Use the full closed candle range, not only its close. If both
            # stop and target were touched in one candle, assume the stop was
            # hit first because OHLC data cannot reveal the intrabar path.
            bar = mark if isinstance(mark, dict) else {}
            try:
                bar_open = _positive(bar.get("candle_open", current), "candle open")
                bar_high = _positive(bar.get("candle_high", current), "candle high")
                bar_low = _positive(bar.get("candle_low", current), "candle low")
                if not bar_low <= min(bar_open, current) <= max(bar_open, current) <= bar_high:
                    raise ValueError("inconsistent closed candle range")
            except (TypeError, ValueError, OverflowError):
                bar_open = bar_high = bar_low = current
            if p["side"] == "BULLISH":
                hit_stop = bar_low <= p["stop"]
                hit_target = bar_high >= p["target"]
                stop_fill = min(p["stop"], bar_open)
                favourable = bar_high
            else:
                hit_stop = bar_high >= p["stop"]
                hit_target = bar_low <= p["target"]
                stop_fill = max(p["stop"], bar_open)
                favourable = bar_low
            if hit_stop:
                events.append(self._close(
                    stop_fill,
                    "TRAILING_STOP" if p.get("trailing_active") else "STOP",
                ))
                closed_this_scan = True
            elif not p.get("trailing_active") and hit_target:
                # Activate protection only; never assume an intrabar path
                # that would allow a newly-created trailing stop to fill.
                self._activate_trailing(p, favourable)
            elif p.get("trailing_active"):
                # Apply the old stop to this bar, then ratchet for the next.
                p["best_price"] = (
                    max(p["best_price"], favourable) if p["side"] == "BULLISH"
                    else min(p["best_price"], favourable)
                )
                self._ratchet_trailing_stop(p)

        # Refresh the UTC day only after marking any open position at the
        # latest validated candle price, so midnight rollover starts from a
        # defensible current equity rather than a stale previous-day mark.
        self._refresh_daily_period(now)
        cumulative_floor = self.initial_capital * (
            1.0 - self.max_loss_percent / 100.0
        )
        current_equity = self.equity
        if current_equity <= cumulative_floor:
            if self.position is not None:
                events.append(self._close(self.position["last_price"], "MAX_LOSS"))
            self.halted = True
            self.halt_reason = "MAX_LOSS"
            self.halt_detail = "cumulative paper loss limit reached during scan"
            closed_this_scan = True
        elif current_equity <= self.daily_loss_floor:
            if self.position is not None:
                events.append(self._close(self.position["last_price"], "DAILY_MAX_LOSS"))
            self.halted = True
            self.halt_reason = "DAILY_MAX_LOSS"
            self.halt_detail = "UTC daily paper loss limit reached during scan"
            closed_this_scan = True

        # Never close and reopen on the same scan: that can create an
        # immediate churn loop on a signal that has not changed.
        if (not self.halted and not closed_this_scan and self.position is None
                and valid and self.cash > 0 and self.cash > cumulative_floor):
            choice = next((candidate for candidate in valid
                           if self.last_entry_candle != {
                               "symbol": candidate["symbol"],
                               "open_time": candidate["candle_open_time"],
                           }), None)
            if choice is None:
                return {"events": events, "candidates": valid,
                        "equity": self.equity, "cash": self.cash,
                        "open_position": None, "closed_trades": len(self.closed_trades),
                        "halted": self.halted, "halt_reason": self.halt_reason}
            entry = choice["price"] * (1 + self.slippage_rate if choice["side"] == "BULLISH"
                                       else 1 - self.slippage_rate)
            stop_distance = 1.5 * choice["risk_range"]
            risk_cash = self.cash * self.risk_percent / 100.0
            # Size for the full estimated stop loss, including entry/exit
            # slippage and both-side fees, rather than price distance alone.
            stop_fill = (entry - stop_distance) * (1 - self.slippage_rate) if choice["side"] == "BULLISH" else (entry + stop_distance) * (1 + self.slippage_rate)
            risk_per_unit = abs(entry - stop_fill) + (entry + stop_fill) * self.fee_rate
            if risk_per_unit <= 0 or not math.isfinite(risk_per_unit):
                return {"events": events, "candidates": valid,
                        "equity": self.equity, "cash": self.cash,
                        "open_position": None, "closed_trades": len(self.closed_trades)}
            quantity = risk_cash / risk_per_unit
            leverage = 1
            if choice["volatility_pct"] <= 1.0:
                leverage = min(3, self.max_leverage)
            elif choice["volatility_pct"] <= 2.0:
                leverage = min(2, self.max_leverage)
            notional = quantity * entry
            max_margin = self.cash * 0.25
            if notional / leverage > max_margin:
                quantity = max_margin * leverage / entry
                notional = quantity * entry
            if quantity > 0 and notional > 0 and notional / leverage <= self.cash:
                stop = entry - stop_distance if choice["side"] == "BULLISH" else entry + stop_distance
                target = entry + 3 * choice["risk_range"] if choice["side"] == "BULLISH" else entry - 3 * choice["risk_range"]
                fee = notional * self.fee_rate
                if fee < self.cash and notional / leverage <= self.cash - fee:
                    self.cash -= fee
                    self.position = {
                        "symbol": choice["symbol"], "side": choice["side"],
                        "entry": entry, "last_price": choice["price"],
                        "stop": stop, "target": target, "quantity": quantity,
                        "notional": notional, "leverage": leverage,
                        "risk_budget": quantity * risk_per_unit,
                        "risk_limit": risk_cash, "fees_entry": fee,
                        "score": choice["score"],
                        "atr": choice["risk_range"], "trailing_active": False,
                        "best_price": choice["price"],
                        "max_favorable_price": entry,
                        "max_adverse_price": entry,
                        "initial_stop_distance": stop_distance,
                        "entry_time_utc": _utc_timestamp(),
                    }
                    self.last_entry_candle = {
                        "symbol": choice["symbol"],
                        "open_time": choice["candle_open_time"],
                    }
                    events.append({"event": "OPENED", "position": dict(self.position)})
        return {"events": events, "candidates": valid,
                "equity": self.equity, "cash": self.cash,
                "open_position": dict(self.position) if self.position else None,
                "closed_trades": len(self.closed_trades),
                "halted": self.halted, "halt_reason": self.halt_reason}


def reconcile_paper_market_tick(engine, symbol, price, gap_detected=False, now=None):
    """Apply the same fail-closed policy to each fresh selected-symbol trade."""
    if gap_detected and engine.position is not None:
        return engine.halt_for_data_gap(symbol, price)
    return engine.process_tick(symbol, price, now=now)
