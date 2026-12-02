"""Strict analysis of 1m, 5m and 15m closed futures candles.

Only complete, exchange-epoch-aligned 5m/15m bars are aggregated from the
validated 1m stream. The 5m/15m signals establish bias; the 1m close is only
an entry trigger and its categorical signal never overrides the higher bias.
"""
import math

MINUTE_MS = 60_000
TRADE_TIMEFRAMES_MINUTES = (1, 5, 15)
MIN_CLOSED_CANDLES_BY_TIMEFRAME = {"1": 23, "5": 3, "15": 0}
AGGREGATED_TIMEFRAMES_MINUTES = (5, 15)


def aggregate_closed_timeframes(candles, now_ms):
    """Return complete epoch-aligned 5m/15m OHLCV bars from contiguous 1m rows."""
    if not isinstance(candles, (list, tuple)):
        raise ValueError("one-minute candles must be a list")
    if isinstance(now_ms, bool):
        raise ValueError("server time must be a finite integer")
    try:
        now = int(now_ms)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("server time must be a finite integer")
    if now <= 0 or str(now) != str(now_ms).strip():
        raise ValueError("server time must be a positive integer")

    rows = []
    previous = None
    for row in candles:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            raise ValueError("invalid one-minute OHLCV row")
        try:
            ts = int(row[0])
            o, h, low, close, volume = (float(row[i]) for i in range(1, 6))
        except (TypeError, ValueError, OverflowError):
            raise ValueError("one-minute OHLCV values must be numeric")
        if isinstance(row[0], bool) or ts < 0 or ts % MINUTE_MS:
            raise ValueError("minute timestamp must be epoch-minute aligned")
        if not all(math.isfinite(x) for x in (o, h, low, close, volume)):
            raise ValueError("OHLCV values must be finite")
        if min(o, h, low, close) <= 0 or volume < 0:
            raise ValueError("OHLC prices must be positive and volume nonnegative")
        if h < low or not low <= o <= h or not low <= close <= h:
            raise ValueError("inconsistent one-minute OHLC range")
        if previous is not None and ts <= previous:
            raise ValueError("one-minute history contains a duplicate or out-of-order row")
        # Missing minute rows are not fabricated. Higher-timeframe aggregation
        # below emits only buckets containing every real constituent minute.
        previous = ts
        rows.append((ts, o, h, low, close, volume))

    result = {}
    for minutes in AGGREGATED_TIMEFRAMES_MINUTES:
        width = minutes * MINUTE_MS
        buckets = {}
        for row in rows:
            ts = row[0]
            bucket_start = (ts // width) * width
            bucket_end = bucket_start + width
            if bucket_end > now:
                continue
            buckets.setdefault(bucket_start, []).append(row)
        complete = []
        for start in sorted(buckets):
            members = buckets[start]
            if len(members) != minutes:
                continue
            if any(members[i][0] != start + i * MINUTE_MS
                   for i in range(minutes)):
                continue
            complete.append([
                start, members[0][1],
                max(item[2] for item in members),
                min(item[3] for item in members),
                members[-1][4], sum(item[5] for item in members),
            ])
        result[minutes] = complete
    return result


def _trend_direction(rows):
    """Infer trend from closed-bar closes, never from candle body color.

    Two bars provide an early directional comparison. With three or more,
    retain the stricter net-move plus latest-close confirmation.
    """
    if not isinstance(rows, (list, tuple)) or len(rows) < 2:
        return "NEUTRAL"
    closes = []
    for row in rows[-3:]:
        try:
            value = float(row[4])
        except (TypeError, ValueError, IndexError, OverflowError):
            return "NEUTRAL"
        if not math.isfinite(value) or value <= 0:
            return "NEUTRAL"
        closes.append(value)
    if len(closes) == 2:
        if closes[1] > closes[0]:
            return "BULLISH"
        if closes[1] < closes[0]:
            return "BEARISH"
        return "NEUTRAL"
    first, middle, last = closes
    if last > first and last >= middle:
        return "BULLISH"
    if last < first and last <= middle:
        return "BEARISH"
    return "NEUTRAL"


def analyze_multi_timeframe(candles, now_ms, analyzer):
    """Use multi-bar higher-timeframe close structure, not candle body color."""
    if not callable(analyzer):
        raise ValueError("analyzer must be callable")
    if not isinstance(candles, (list, tuple)):
        raise ValueError("one-minute candles must be a list")

    one_minute = analyzer(candles)
    if not isinstance(one_minute, dict):
        raise ValueError("one-minute analyzer returned an invalid result")

    aggregated = aggregate_closed_timeframes(candles, now_ms)
    counts = {"1": one_minute.get("closed_candles", 0)}
    signals = {"1": one_minute.get("signal", "NEUTRAL")}
    atr_by_timeframe = {}
    risk_range_by_timeframe = {}
    closes = {}
    required_counts = MIN_CLOSED_CANDLES_BY_TIMEFRAME
    if type(one_minute.get("closed_candles")) is int and one_minute["closed_candles"] >= 23:
        try:
            one_minute_atr = float(one_minute.get("atr14"))
            if math.isfinite(one_minute_atr) and one_minute_atr > 0:
                atr_by_timeframe["1"] = one_minute_atr
        except (TypeError, ValueError, OverflowError):
            pass

    for minutes in AGGREGATED_TIMEFRAMES_MINUTES:
        rows = aggregated[minutes]
        counts[str(minutes)] = len(rows)
        required = required_counts[str(minutes)]
        if len(rows) < required:
            continue
        # Two closed 15m bars permit an early close-to-close direction;
        # 5m retains the stricter three-bar structure.
        minimum_directional_rows = 2 if minutes == 15 else 3
        if len(rows) < minimum_directional_rows:
            signals[str(minutes)] = "NEUTRAL"
            continue
        selected = rows[-3:] if len(rows) >= 3 else rows[-2:]
        # Trend follows the sequence of closed prices, not candle body color.
        # A red 15m body may still sit inside a rising 15m price structure.
        signals[str(minutes)] = _trend_direction(selected)
        closes[str(minutes)] = int(rows[-1][0])

    # A full 5m ATR(14) is not available from the warm-up window.
    # Use the largest true range of the two latest completed bars as a
    # conservative stop-distance proxy instead.
    five_rows = aggregated[5]
    if len(five_rows) >= 2:
        recent = five_rows[-2:]
        ranges = []
        # True range for the first selected bar must use the close of the
        # immediately preceding 5m bar; using its own close understates a
        # gap move and can produce an artificially tight protective stop.
        previous_close = five_rows[-3][4] if len(five_rows) >= 3 else recent[0][4]
        for row in recent:
            high, low = row[2], row[3]
            true_range = max(
                high - low, abs(high - previous_close),
                abs(low - previous_close),
            )
            ranges.append(true_range)
            previous_close = row[4]
        risk_range = max(ranges)
        if math.isfinite(risk_range) and risk_range > 0:
            risk_range_by_timeframe["5"] = risk_range

    # Entry warm-up is anchored to 23 closed 1m candles and three complete
    # 5m candles. A 15m bar is informative, not a mandatory 30-minute delay.
    # Once two 15m bars exist, a clear opposite direction blocks entry; a
    # neutral/immature 15m reading does not veto an otherwise valid 5m trend.
    ready = (
        type(counts.get("1")) is int and counts["1"] >= 23
        and counts.get("5", 0) >= 3
    )
    five_minute_direction = signals.get("5")
    fifteen_minute_confirmed = counts.get("15", 0) >= 2
    fifteen_minute_direction = signals.get("15")
    higher_timeframe_conflict = bool(
        fifteen_minute_confirmed
        and fifteen_minute_direction in ("BULLISH", "BEARISH")
        and five_minute_direction in ("BULLISH", "BEARISH")
        and fifteen_minute_direction != five_minute_direction
    )
    bias_agreement = bool(
        ready and five_minute_direction in ("BULLISH", "BEARISH")
        and not higher_timeframe_conflict
    )
    bias = five_minute_direction if bias_agreement else None

    # The noisy 1m signal label is deliberately NOT used as the trend filter.
    # Entry timing requires a closed 1m close beyond SMA10 with RSI on the
    # matching side of 50, while avoiding extreme momentum/chasing.
    entry_direction = None
    try:
        price = float(one_minute["price"])
        sma10 = float(one_minute["sma10"])
        rsi = float(one_minute["rsi14"])
        if all(math.isfinite(value) for value in (price, sma10, rsi)):
            if price > sma10 and 50.0 < rsi < 70.0:
                entry_direction = "BULLISH"
            elif price < sma10 and 30.0 < rsi < 50.0:
                entry_direction = "BEARISH"
    except (KeyError, TypeError, ValueError, OverflowError):
        entry_direction = None

    entry_trigger = bool(bias_agreement and entry_direction == bias)
    base = dict(one_minute)
    result = dict(base)
    result["signal"] = bias if entry_trigger else "NEUTRAL"
    result["timeframe_analysis"] = {
        "ready": ready,
        "agreement": bias_agreement,
        "direction": bias,
        "entry_trigger": entry_trigger,
        "15m_confirmation_ready": fifteen_minute_confirmed,
        "one_minute_gap_count": int(one_minute.get("gap_count", 0) or 0),
        "one_minute_missing_intervals": int(one_minute.get("missing_intervals", 0) or 0),
        "entry_trigger_direction": entry_direction,
        "required_minutes": list(TRADE_TIMEFRAMES_MINUTES),
        "closed_candles": counts,
        "signals": signals,
        "atr14_by_timeframe": atr_by_timeframe,
        "risk_range_by_timeframe": risk_range_by_timeframe,
        "last_closed_open_times": closes,
    }
    return result
