"""Conservative one-minute candle builder for normalized Tabdeal trade events.

Only validated last-trade events belong here. Order-book prices must never be
passed as trades. A timestamp gap or an unsequenced/older-bucket out-of-order event invalidates
warm-up so technical indicators cannot silently span missing market data. A
sequenced late print in the still-forming minute may refine OHLCV without
rewinding the live price mark.
"""
import math
import re
from collections import deque


MIN_MONITOR_CANDLES = 5
MIN_ANALYSIS_CANDLES = 23
# If no complete minute was missed, verified closed bars can remain the indicator
# window while the forming reconnect bucket is excluded. Any confirmed missing
# minute requires 23 fully observed contiguous post-gap candles.
MAX_RETAINED_RECONNECT_MISSING_MINUTES = 2


class TradeCandleBuilder:
    def __init__(self, symbol, interval_ms=60_000, max_candles=500):
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]+_USDT", symbol):
            raise ValueError("symbol must be an exchange-native USDT futures symbol")
        if isinstance(interval_ms, bool) or not isinstance(interval_ms, int) or interval_ms <= 0:
            raise ValueError("interval_ms must be a positive integer")
        if isinstance(max_candles, bool) or not isinstance(max_candles, int) or max_candles < 52:
            raise ValueError("max_candles must be an integer of at least 52")
        self.symbol = symbol
        self.interval_ms = interval_ms
        self.closed = deque(maxlen=max_candles)
        self.current = None
        self.last_timestamp_ms = None
        self.last_sequence = None
        # Track sequence IDs within the active minute so delayed, distinct
        # prints can refine OHLCV without moving the stream sequence backwards.
        self._current_sequences = set()
        self.rejected = 0
        self.rejection_reasons = {}
        self.gaps = 0
        self.reconnect_count = 0
        self.partial_buckets_discarded = 0
        self.history_clear_count = 0
        self.last_history_clear_reason = ""
        self.last_gap_missing_minutes = None
        self.last_reset_reason = "startup_partial_bucket_pending"
        # The first bucket after subscription/reconnect may be only partially observed.
        self.discard_next_close = True
        # Reuse closed candles only when the stream resumes in the same minute.
        self._resume_bucket = None
        self._resume_last_timestamp_ms = None
        self._reconnect_warmup_pending = False
        # A restored cache may support analysis while the first live bucket
        # is forming, but that bucket itself is incomplete and must be dropped.
        self._restored_partial_bucket = False
        self._preserve_history_after_partial = False
        self._fresh_contiguous_required = False
        self._fresh_contiguous_start_open_time = None

    @staticmethod
    def _positive(value, name):
        if isinstance(value, bool):
            raise ValueError("{} must be positive and finite".format(name))
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("{} must be positive and finite".format(name))
        if not math.isfinite(number) or number <= 0:
            raise ValueError("{} must be positive and finite".format(name))
        return number

    def _reject(self, reason):
        self.rejected += 1
        self.rejection_reasons[reason] = self.rejection_reasons.get(reason, 0) + 1
        return {"accepted": False, "reason": reason}

    def _invalidate_after_out_of_order(self):
        """Exclude a candle window after a late trade was rejected.

        During an already-pending reconnect check, older replay frames are
        expected and must not restart that check. Otherwise, a late event can
        make the current or most recently finalized OHLCV incomplete. Retain
        verified history for diagnostics, but require a new contiguous tail.
        """
        if self._resume_bucket is not None:
            return False

        self.gaps += 1
        self.last_gap_missing_minutes = 0
        self.last_reset_reason = "out_of_order_trade_invalidated_warmup"
        self._current_sequences = set()

        if self.current is not None:
            interrupted_bucket = self.current["open_time"]
            self._resume_bucket = interrupted_bucket
            self._resume_last_timestamp_ms = self.last_timestamp_ms
            self._fresh_contiguous_start_open_time = interrupted_bucket + self.interval_ms
            self._fresh_contiguous_required = bool(self.closed)
            self._reconnect_warmup_pending = bool(self.closed)
            self._restored_partial_bucket = bool(self.closed)
            self._preserve_history_after_partial = bool(self.closed)
            self.discard_next_close = not bool(self.closed)
            self.current = None
        elif self.closed:
            last_closed_bucket = self.closed[-1][0]
            self._resume_bucket = last_closed_bucket
            self._resume_last_timestamp_ms = last_closed_bucket + self.interval_ms - 1
            self._fresh_contiguous_start_open_time = last_closed_bucket + 2 * self.interval_ms
            self._fresh_contiguous_required = True
            self._reconnect_warmup_pending = True
            self._restored_partial_bucket = True
            self._preserve_history_after_partial = True
            self.discard_next_close = False
        else:
            self._resume_bucket = None
            self._resume_last_timestamp_ms = None
            self._fresh_contiguous_start_open_time = None
            self._fresh_contiguous_required = False
            self._reconnect_warmup_pending = False
            self._restored_partial_bucket = False
            self._preserve_history_after_partial = False
            self.discard_next_close = True
        return True

    def add_trade(self, trade):
        """Add one normalized trade; return a compact acceptance diagnostic."""
        if not isinstance(trade, dict) or trade.get("ok") is False:
            return self._reject("invalid_trade")
        if str(trade.get("symbol", "")).upper() != self.symbol:
            return self._reject("symbol_mismatch")
        try:
            price = self._positive(trade.get("price"), "price")
            quantity = self._positive(trade.get("quantity"), "quantity")
            timestamp = trade.get("timestamp_ms")
            if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
                raise ValueError("timestamp_ms must be a positive integer")
            if timestamp > 10_000_000_000_000:
                raise ValueError("timestamp_ms is outside supported range")
            sequence = trade.get("sequence")
            if sequence is not None and (isinstance(sequence, bool) or
                    not isinstance(sequence, int) or sequence < 0):
                raise ValueError("sequence must be a nonnegative integer")
        except (ValueError, TypeError, OverflowError):
            return self._reject("invalid_fields")

        bucket = timestamp - (timestamp % self.interval_ms)
        if self.last_timestamp_ms is not None and timestamp < self.last_timestamp_ms:
            # A delayed event inside the still-forming minute can be merged
            # safely into OHLCV only when its sequence is not a replay/older ID.
            # Never rewind the live mark or timestamp for a candle-only event.
            if self.current is not None and bucket == self.current["open_time"]:
                if sequence is None:
                    invalidated = self._invalidate_after_out_of_order()
                    result = self._reject("out_of_order")
                    if invalidated:
                        result.update({
                            "gap_detected": True,
                            "risk_gap_detected": False,
                            "missing_minutes": 0,
                            "closed_candles": len(self.closed),
                            "ready": self.is_ready,
                        })
                    return result
                # A lower sequence can still be a legitimate delayed print
                # from this same forming minute. Deduplicate within the bucket,
                # but never rewind the global sequence watermark.
                if sequence in self._current_sequences:
                    return self._reject("duplicate_sequence")
                new_volume = self.current["volume"] + quantity
                if not math.isfinite(new_volume):
                    self.reset_after_gap()
                    return self._reject("volume_overflow")
                self.current["high"] = max(self.current["high"], price)
                self.current["low"] = min(self.current["low"], price)
                self.current["volume"] = new_volume
                # Older persisted builders may not contain first_timestamp.
                # Fall back to the bucket start so we preserve their existing open.
                first_timestamp = self.current.get(
                    "first_timestamp", self.current["open_time"]
                )
                if timestamp < first_timestamp:
                    self.current["first_timestamp"] = timestamp
                    self.current["open"] = price
                if sequence is not None:
                    self._current_sequences.add(sequence)
                    if self.last_sequence is None or sequence > self.last_sequence:
                        self.last_sequence = sequence
                return {
                    "accepted": True, "gap_detected": False,
                    "risk_gap_detected": False, "missing_minutes": 0,
                    "closed_candles": len(self.closed), "ready": self.is_ready,
                    "candle_only": True,
                }
            invalidated = self._invalidate_after_out_of_order()
            result = self._reject("out_of_order")
            if invalidated:
                result.update({
                    "gap_detected": True,
                    "risk_gap_detected": False,
                    "missing_minutes": 0,
                    "closed_candles": len(self.closed),
                    "ready": self.is_ready,
                })
            return result
        if sequence is not None and sequence in self._current_sequences:
            return self._reject("duplicate_sequence")
        if sequence is not None and self.last_sequence is not None:
            if sequence == self.last_sequence:
                return self._reject("duplicate_sequence")
            if sequence < self.last_sequence:
                return self._reject("older_sequence")
        gap_detected = False
        risk_gap_detected = False
        resume_gap_handled = False
        if self._resume_bucket is not None:
            # A reconnect may replay an older event from the same minute.
            # Do not let it rewind the stream or trigger a paper exit at an
            # obsolete price. Keep the resume check pending until a newer tick.
            if (self._resume_last_timestamp_ms is not None
                    and timestamp <= self._resume_last_timestamp_ms):
                # Without a sequence ID, an equal-timestamp replay cannot be
                # distinguished from a new trade in the same millisecond.
                # Reject it conservatively so reconnect replay cannot double-count.
                return self._reject("out_of_order")
            # Keep a short reconnect discontinuity explicit rather than
            # throwing away older diagnostic history. The first resumed
            # bucket is partial and is dropped; entry analysis remains blocked
            # until 23 fully observed contiguous post-reconnect candles exist.
            # At most two missing minute bars are tolerated; larger gaps fail closed.
            # Compare the resumed event with the bucket that was actually
            # interrupted, not the preceding closed candle. The latter is one
            # minute older whenever a forming candle existed at disconnect and
            # falsely classifies the normal next-minute rollover as a missing bar.
            # The immediately following minute is a normal reconnect:
            # the interrupted forming candle is partial, but no complete
            # minute was missed. For every later resume, count the omitted
            # interrupted candle as well as any full minutes absent after it,
            # anchored to the last verified closed candle (the established
            # diagnostic contract used by gap thresholds and tests).
            adjacent_resume = bucket == self._resume_bucket + self.interval_ms
            reference_bucket = (
                self.closed[-1][0] if self.closed else self._resume_bucket
            )
            missing_minutes = 0 if adjacent_resume else max(
                0, (bucket - reference_bucket) // self.interval_ms - 1
            )
            if missing_minutes > 0:
                gap_detected = True
                risk_gap_detected = True
                self.last_gap_missing_minutes = missing_minutes
                # The resumed bucket is partial; the next minute is the first
                # eligible fully observed candle after this confirmed gap.
                self._fresh_contiguous_start_open_time = bucket + self.interval_ms
                self.gaps += 1
                if missing_minutes <= MAX_RETAINED_RECONNECT_MISSING_MINUTES and self.closed:
                    self.last_reset_reason = "short_reconnect_gap_retained"
                    # A short, bounded reconnect gap invalidates fresh entries
                    # until warm-up completes, but it does not force-close an
                    # existing paper position at an arbitrary reconnect mark.
                    # Its next fresh tick still runs the normal stop/target checks.
                    risk_gap_detected = False
                    self._preserve_history_after_partial = True
                    self._restored_partial_bucket = True
                    self._fresh_contiguous_required = True
                    self.discard_next_close = False
                    self._reconnect_warmup_pending = True
                else:
                    # A confirmed long gap invalidates the analysis window, not
                    # the historical candles themselves. Retain the verified
                    # pre-gap rows in memory/archive for history and diagnostics,
                    # while requiring a completely new 23-candle contiguous run
                    # before analysis can resume. The first resumed bucket is
                    # partial and must be discarded; candles_for_analysis()
                    # exposes only the newest contiguous post-gap suffix.
                    self.last_reset_reason = "confirmed_reconnect_gap_history_retained"
                    self._fresh_contiguous_required = True
                    if self.closed:
                        self._preserve_history_after_partial = True
                        self._restored_partial_bucket = True
                        self.discard_next_close = False
                        self._reconnect_warmup_pending = True
                    else:
                        self._preserve_history_after_partial = False
                        self._restored_partial_bucket = False
                        self.discard_next_close = True
                        self._reconnect_warmup_pending = False
            else:
                # No complete minute was missed. Previously closed candles
                # remain a valid contiguous indicator window. The analyzer drops
                # the final forming row, so the partially observed resume bucket
                # is never used as OHLCV input. Once that partial bucket rolls
                # over, the normal fresh-contiguous gate starts at the next full bar.
                if self.closed:
                    self._preserve_history_after_partial = True
                    self._restored_partial_bucket = True
                    self.discard_next_close = False
                    self._reconnect_warmup_pending = False
            self._resume_bucket = None
            self._resume_last_timestamp_ms = None
            resume_gap_handled = True
        if self.current is None:
            self._current_sequences = set()
            if self.closed:
                last_closed_bucket = self.closed[-1][0]
                if bucket <= last_closed_bucket:
                    return self._reject("late_after_finalization")
                if bucket != last_closed_bucket + self.interval_ms:
                    if not resume_gap_handled:
                        # A watermark may finalize the last candle while no
                        # trade is arriving. When the next trade finally comes,
                        # a missing minute is a continuity break, not a reason
                        # to erase the verified closed history. Retain those
                        # rows for diagnostics/archive, but exclude them from
                        # analysis until 23 fully observed post-gap candles
                        # have closed. The first resumed bucket is partial.
                        self.gaps += 1
                        self._fresh_contiguous_required = True
                        self._fresh_contiguous_start_open_time = bucket + self.interval_ms
                        self.last_gap_missing_minutes = max(
                            0, (bucket - last_closed_bucket) // self.interval_ms - 1
                        )
                        self.last_reset_reason = "timestamp_gap_after_finalization_history_retained"
                        risk_gap_detected = True
                        self.discard_next_close = False
                        self._reconnect_warmup_pending = True
                        self._restored_partial_bucket = True
                        self._preserve_history_after_partial = True
                        gap_detected = True
            self.current = self._new_candle(bucket, price, quantity, timestamp)
        elif bucket < self.current["open_time"]:
            return self._reject("out_of_order")
        elif bucket == self.current["open_time"]:
            if timestamp < self.current["last_timestamp"]:
                return self._reject("out_of_order")
            # A finite trade quantity can still overflow accumulated candle volume.
            # Never retain or publish a non-finite OHLCV row: invalidate warm-up
            # and force a fresh contiguous run instead of silently dropping data.
            new_volume = self.current["volume"] + quantity
            if not math.isfinite(new_volume):
                self.reset_after_gap()
                return self._reject("volume_overflow")
            self._update_candle(self.current, price, quantity, timestamp)
        else:
            previous_bucket = self.current["open_time"]
            if self._restored_partial_bucket:
                # Keep validated cached closed candles usable while this first
                # live bucket is forming, but never promote that partial bucket
                # to a closed OHLCV row. Its omission creates a real interval
                # break, so invalidate/archive the cache at this boundary.
                self._restored_partial_bucket = False
                self.partial_buckets_discarded += 1
                if self._preserve_history_after_partial:
                    # The interrupted reconnect bucket is intentionally omitted.
                    # A short, explicitly recorded time gap is allowed in the
                    # 1m indicator window; higher timeframes still use only
                    # complete epoch-aligned buckets.
                    self._preserve_history_after_partial = False
                    self._fresh_contiguous_required = True
                    # First fully observed candle after the omitted reconnect bucket.
                    # Pre-gap rows remain archived but never count toward warm-up.
                    self._fresh_contiguous_start_open_time = bucket
                    self.last_reset_reason = "reconnect_partial_bucket_discarded_history_retained"
                    # Keep the recovery gate closed until 23 contiguous full
                    # post-reconnect buckets have closed and been appended.
                    self._reconnect_warmup_pending = True
                else:
                    if self.closed:
                        self.closed.clear()
                        self.history_clear_count += 1
                        self.gaps += 1
                        gap_detected = True
                        risk_gap_detected = True
                        self.last_history_clear_reason = "history_cleared_after_restored_partial_bucket"
                        self.last_reset_reason = "history_cleared_after_restored_partial_bucket"
                    self._reconnect_warmup_pending = False
            elif not self.discard_next_close:
                self.closed.append(self._as_row(self.current))
                # One complete candle has joined the fresh contiguous tail.
                self._reconnect_warmup_pending = False
            else:
                self.discard_next_close = False
                self.partial_buckets_discarded += 1
                self.last_reset_reason = "first_partial_bucket_discarded"
                # The first post-startup/reconnect bucket is intentionally
                # discarded because it was only partially observed. Retained
                # cached/pre-reconnect candles end before that missing bucket,
                # so keeping them would create a silent one-minute hole in the
                # next analysis window. Restart warm-up from fully observed live
                # candles instead of passing a discontinuous series to indicators.
                if self.closed:
                    self.closed.clear()
                    self.history_clear_count += 1
                    self.gaps += 1
                    gap_detected = True
                    risk_gap_detected = True
                    self.last_history_clear_reason = "history_cleared_after_partial_bucket"
                    self.last_reset_reason = "history_cleared_after_partial_bucket"
                self._reconnect_warmup_pending = False
            if bucket != previous_bucket + self.interval_ms:
                if not gap_detected:
                    self.gaps += 1
                gap_detected = True
                risk_gap_detected = True
                # Keep verified pre-gap candles for archive/diagnostics. The
                # resumed bucket is partial; discard it at rollover and begin
                # the new analysis suffix with the next fully observed minute.
                self._fresh_contiguous_start_open_time = bucket + self.interval_ms
                self._fresh_contiguous_required = True
                self._restored_partial_bucket = True
                self._preserve_history_after_partial = True
                self._reconnect_warmup_pending = True
                self.last_gap_missing_minutes = max(
                    0, (bucket - previous_bucket) // self.interval_ms - 1
                )
                self.last_reset_reason = "timestamp_gap_history_retained"
                self.discard_next_close = False
            self.current = self._new_candle(bucket, price, quantity, timestamp)
            self._current_sequences = {sequence} if sequence is not None else set()

        self.last_timestamp_ms = timestamp
        if sequence is not None:
            self.last_sequence = sequence
            self._current_sequences.add(sequence)
        return {"accepted": True, "gap_detected": gap_detected,
                "risk_gap_detected": risk_gap_detected,
                "missing_minutes": (self.last_gap_missing_minutes if gap_detected else 0),
                "closed_candles": len(self.closed), "ready": self.is_ready}

    def finalize_due(self, watermark_ms, grace_ms=30_000):
        """Close a fully observed candle only after the exchange-time watermark passes it.

        The caller supplies a market-wide event-time watermark from the validated
        broadcast stream. The grace window rejects ordinary delayed events;
        startup, reconnect, and restored partial buckets are never finalized.
        """
        if (isinstance(watermark_ms, bool) or not isinstance(watermark_ms, int)
                or watermark_ms <= 0):
            raise ValueError("watermark_ms must be a positive integer")
        if (isinstance(grace_ms, bool) or not isinstance(grace_ms, int)
                or grace_ms < 0):
            raise ValueError("grace_ms must be a nonnegative integer")
        if self.current is None:
            return {"finalized": False, "reason": "no_forming_candle"}
        if self.discard_next_close or self._restored_partial_bucket or self._reconnect_warmup_pending:
            return {"finalized": False, "reason": "partial_or_reconnect_bucket"}
        close_after = self.current["open_time"] + self.interval_ms + grace_ms
        if watermark_ms < close_after:
            return {"finalized": False, "reason": "watermark_not_due"}
        row = self._as_row(self.current)
        self.closed.append(row)
        self.current = None
        self._current_sequences = set()
        return {"finalized": True, "reason": "watermark_passed",
                "closed_open_time": row[0], "closed_candles": len(self.closed)}

    def restore_closed_candles(self, rows):
        """Seed indicators from any verified contiguous cache, pending live continuity."""
        if not isinstance(rows, (list, tuple)) or len(rows) < 1:
            raise ValueError("at least 1 closed candle is required")
        previous = None
        normalized = []
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) != 6:
                raise ValueError("cached candle must have six OHLCV fields")
            stamp = row[0]
            if isinstance(stamp, bool) or not isinstance(stamp, int):
                raise ValueError("cached candle timestamp must be an integer")
            if stamp <= 0 or stamp % self.interval_ms:
                raise ValueError("cached candle timestamp is not interval-aligned")
            if previous is not None and stamp - previous != self.interval_ms:
                raise ValueError("cached candle history contains a gap")
            previous = stamp
            normalized.append(list(row))
        self.closed.clear()
        self.closed.extend(normalized[-self.closed.maxlen:])
        self.current = None
        self.last_timestamp_ms = None
        self.last_sequence = None
        self._current_sequences = set()
        # A cache contains only fully closed candles. If the first live trade
        # arrives in the immediately following minute, its forming candle is
        # valid alongside that history; do not discard it and erase the cache.
        # _resume_bucket enforces exact minute continuity before the cache can
        # be used. A skipped full minute still clears the active history.
        # The first live bucket after process startup is only partially
        # observed. It may be used as a forming candle (analysis excludes it),
        # but must be discarded at its close; never append it as full OHLCV.
        self.discard_next_close = False
        self._restored_partial_bucket = True
        self._resume_bucket = self.closed[-1][0]
        self._resume_last_timestamp_ms = self._resume_bucket + self.interval_ms - 1
        self._reconnect_warmup_pending = False
        self._fresh_contiguous_required = False
        self._fresh_contiguous_start_open_time = None
        return len(self.closed)

    def reset_after_reconnect(self):
        """Preserve closed history when reconnecting between candle buckets."""
        self.reconnect_count += 1
        self.last_reset_reason = "websocket_reconnect_pending_continuity_check"
        if self.current is not None:
            # An interrupted forming candle is partial. Retain closed rows only
            # provisionally and verify the first resumed trade against its bucket.
            self._resume_bucket = self.current["open_time"]
            self._resume_last_timestamp_ms = self.last_timestamp_ms
            self._fresh_contiguous_start_open_time = self._resume_bucket + self.interval_ms
            self._reconnect_warmup_pending = True
            # The in-progress candle was interrupted by the socket close. Mark
            # it as the one partial bucket to discard on the first resumed
            # rollover, while retaining the verified closed history. Without
            # this flag, the generic startup-partial path clears all closed bars
            # and incorrectly reports a fatal data gap after an ordinary reconnect.
            if self.closed:
                self.discard_next_close = False
                self._restored_partial_bucket = True
                self._preserve_history_after_partial = True
            else:
                # With no verified closed history there is nothing to preserve.
                # Treat the resumed forming minute as a normal partial startup
                # bucket and release the warm-up gate at its rollover.
                self.discard_next_close = True
                self._restored_partial_bucket = False
                self._preserve_history_after_partial = False
        elif self.closed:
            # The previous candle was already finalized before the disconnect.
            # Anchor continuity to that closed candle instead of erasing all
            # history merely because there was no forming candle at disconnect.
            # The first live bucket may support analysis while forming, but is
            # never promoted to a full candle; history is cleared at its close.
            self._resume_bucket = self.closed[-1][0]
            self._resume_last_timestamp_ms = self._resume_bucket + self.interval_ms - 1
            # The first resumed bucket is partial; warm-up starts one minute later.
            self._fresh_contiguous_start_open_time = self._resume_bucket + 2 * self.interval_ms
            self._reconnect_warmup_pending = True
            self.discard_next_close = False
            self._restored_partial_bucket = True
            self._preserve_history_after_partial = True
            self.last_reset_reason = "reconnect_waiting_for_adjacent_bucket"
        else:
            self._resume_bucket = None
            self._resume_last_timestamp_ms = None
            self._reconnect_warmup_pending = False
            self.discard_next_close = True
            self._restored_partial_bucket = False
            self._preserve_history_after_partial = False
            self._fresh_contiguous_start_open_time = None
            self.last_reset_reason = "reconnect_without_closed_history"
        self.current = None
        self.last_timestamp_ms = None
        self.last_sequence = None
        self._current_sequences = set()

    def reset_after_gap(self):
        """Discard all history after a confirmed data gap."""
        self.closed.clear()
        self.current = None
        self.last_timestamp_ms = None
        self.last_sequence = None
        self._current_sequences = set()
        self._resume_bucket = None
        self._resume_last_timestamp_ms = None
        self._reconnect_warmup_pending = False
        self.gaps += 1
        self.history_clear_count += 1
        self.last_history_clear_reason = "explicit_gap_reset"
        self.last_reset_reason = "explicit_gap_reset"
        self.discard_next_close = True
        self._restored_partial_bucket = False
        self._preserve_history_after_partial = False
        self._fresh_contiguous_required = False
        self._fresh_contiguous_start_open_time = None

    @staticmethod
    def _new_candle(bucket, price, quantity, timestamp):
        return {"open_time": bucket, "open": price, "high": price,
                "low": price, "close": price, "volume": quantity,
                "first_timestamp": timestamp, "last_timestamp": timestamp}

    @staticmethod
    def _update_candle(candle, price, quantity, timestamp):
        candle["high"] = max(candle["high"], price)
        candle["low"] = min(candle["low"], price)
        candle["close"] = price
        candle["volume"] += quantity
        candle["last_timestamp"] = timestamp

    @staticmethod
    def _as_row(candle):
        return [candle["open_time"], candle["open"], candle["high"],
                candle["low"], candle["close"], candle["volume"]]

    @property
    def monitor_ready(self):
        """Five complete candles permit early monitoring, never technical entry."""
        return len(self.closed) >= MIN_MONITOR_CANDLES

    def preliminary_trend(self):
        """Summarize the last five closed candles without creating a trade signal."""
        if not self.monitor_ready:
            return None
        rows = list(self.closed)[-MIN_MONITOR_CANDLES:]
        first_close = float(rows[0][4])
        last_close = float(rows[-1][4])
        change_pct = (last_close / first_close - 1.0) * 100.0
        if not math.isfinite(change_pct):
            return None
        direction = "UP" if change_pct > 0 else "DOWN" if change_pct < 0 else "FLAT"
        return {"trend": direction, "change_pct": change_pct,
                "candles": MIN_MONITOR_CANDLES, "signal": None,
                "trade_allowed": False}

    def _contiguous_closed_tail_count(self):
        """Count only the newest uninterrupted run of fully closed candles."""
        rows = list(self.closed)
        if not rows:
            return 0
        fresh_start = self._fresh_contiguous_start_open_time
        # A long reconnect gap leaves pre-gap rows in the durable archive and
        # in diagnostic history. They must not count as fresh warm-up.
        if fresh_start is not None and rows[-1][0] < fresh_start:
            return 0
        count = 1
        for index in range(len(rows) - 1, 0, -1):
            if fresh_start is not None and rows[index - 1][0] < fresh_start:
                break
            if rows[index][0] - rows[index - 1][0] != self.interval_ms:
                break
            count += 1
        return count

    @property
    def is_ready(self):
        # Retained pre-gap candles are useful for diagnostics, but cannot be
        # mixed into the active indicator window. Require 23 consecutive
        # post-gap closed candles plus the current forming candle.
        contiguous = self._contiguous_closed_tail_count()
        usable_closed = contiguous if self._fresh_contiguous_required else len(self.closed)
        forming_is_adjacent = (
            self.current is not None and bool(self.closed)
            and self.current["open_time"] == self.closed[-1][0] + self.interval_ms
        )
        return (usable_closed >= MIN_ANALYSIS_CANDLES and forming_is_adjacent
                and not self.discard_next_close and not self._reconnect_warmup_pending)

    def candles_for_analysis(self):
        """Return only a safe analysis window plus the current forming candle."""
        rows = list(self.closed)
        if self._fresh_contiguous_required:
            # After a confirmed reconnect gap, older retained bars are archival
            # only. Feed indicators exclusively the newest uninterrupted run.
            contiguous = self._contiguous_closed_tail_count()
            rows = rows[-contiguous:] if contiguous else []
        if self.current is not None:
            rows.append(self._as_row(self.current))
        return rows

    def status(self):
        contiguous = self._contiguous_closed_tail_count()
        usable_closed = contiguous if self._fresh_contiguous_required else len(self.closed)
        forming_open = (
            self.current.get("open_time") if isinstance(self.current, dict) else None
        )
        last_closed_open = self.closed[-1][0] if self.closed else None
        forming_adjacent = bool(
            forming_open is not None and last_closed_open is not None
            and forming_open == last_closed_open + self.interval_ms
        )
        blockers = []
        if usable_closed < MIN_ANALYSIS_CANDLES:
            blockers.append("insufficient_contiguous_closed_candles")
        if self.current is None:
            blockers.append("missing_forming_candle")
        elif self.closed and not forming_adjacent:
            blockers.append("forming_candle_not_adjacent")
        if self.discard_next_close:
            blockers.append("first_partial_candle_pending")
        if self._resume_bucket is not None:
            blockers.append("reconnect_continuity_check_pending")
        if self._reconnect_warmup_pending:
            blockers.append("reconnect_warmup_pending")
        return {"symbol": self.symbol, "closed_candles": len(self.closed),
                "has_forming_candle": self.current is not None,
                "forming_open_time_ms": forming_open,
                "last_closed_open_time_ms": last_closed_open,
                "forming_adjacent": forming_adjacent,
                "monitor_ready": self.monitor_ready,
                "analysis_required_candles": MIN_ANALYSIS_CANDLES,
                "contiguous_closed_candles": contiguous,
                "usable_closed_candles": usable_closed,
                "fresh_contiguous_required": self._fresh_contiguous_required,
                "discard_next_close": self.discard_next_close,
                "ready_blockers": blockers,
                "ready": self.is_ready, "gaps": self.gaps,
                "reconnect_check_pending": self._resume_bucket is not None,
                "reconnect_warmup_pending": self._reconnect_warmup_pending,
                "rejected_trades": self.rejected,
                "rejection_reasons": dict(self.rejection_reasons),
                "reconnect_count": self.reconnect_count,
                "partial_buckets_discarded": self.partial_buckets_discarded,
                "history_clear_count": self.history_clear_count,
                "last_history_clear_reason": self.last_history_clear_reason,
                "last_gap_missing_minutes": self.last_gap_missing_minutes,
                "fresh_contiguous_start_open_time_ms": self._fresh_contiguous_start_open_time,
                "last_reset_reason": self.last_reset_reason}
