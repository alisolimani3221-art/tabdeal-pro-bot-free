import unittest

from market_candles import TradeCandleBuilder
from risk_analysis import analyze_klines


class TradeCandleBuilderTests(unittest.TestCase):
    def trade(self, minute, second=1, price=100, quantity=2, sequence=None):
        value = {"symbol": "BTC_USDT", "price": price, "quantity": quantity,
                 "timestamp_ms": minute * 60_000 + second * 1000}
        if sequence is not None:
            value["sequence"] = sequence
        return value

    def test_builds_ohlcv_from_valid_trades(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(99, 1, 99, 1, 1))  # partial first bucket
        builder.add_trade(self.trade(100, 1, 100, 2, 2))
        builder.add_trade(self.trade(100, 20, 105, 3, 3))
        builder.add_trade(self.trade(101, 1, 102, 4, 4))
        rows = builder.candles_for_analysis()
        self.assertEqual(rows[0], [6_000_000, 100.0, 105.0, 100.0, 105.0, 5.0])
        self.assertEqual(rows[1], [6_060_000, 102.0, 102.0, 102.0, 102.0, 4.0])

    def test_rejects_wrong_symbol_and_invalid_fields(self):
        builder = TradeCandleBuilder("BTC_USDT")
        self.assertEqual(builder.add_trade(self.trade(100) | {"symbol": "ETH_USDT"})["reason"],
                         "symbol_mismatch")
        for patch in ({"price": True}, {"quantity": 0}, {"timestamp_ms": -1}):
            self.assertFalse(builder.add_trade(self.trade(100) | patch)["accepted"])

    def test_rejects_out_of_order_and_duplicate_sequence(self):
        builder = TradeCandleBuilder("BTC_USDT")
        self.assertTrue(builder.add_trade(self.trade(100, 20, sequence=9))["accepted"])
        late_same_minute = builder.add_trade(self.trade(100, 10, sequence=10))
        self.assertTrue(late_same_minute["accepted"])
        self.assertTrue(late_same_minute["candle_only"])
        self.assertFalse(late_same_minute["gap_detected"])
        self.assertIsNotNone(builder.current)
        duplicate = builder.add_trade(self.trade(100, 30, sequence=10))
        self.assertEqual(duplicate["reason"], "duplicate_sequence")
        late_previous_minute = builder.add_trade(self.trade(99, 50, sequence=11))
        self.assertEqual(late_previous_minute["reason"], "out_of_order")
        self.assertTrue(late_previous_minute["gap_detected"])
        self.assertFalse(late_previous_minute["risk_gap_detected"])
        self.assertIsNone(builder.current)
        self.assertEqual(builder.status()["last_reset_reason"],
                         "out_of_order_trade_invalidated_warmup")

    def test_delayed_distinct_older_sequence_in_same_minute_does_not_restart_warmup(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute, second=10, sequence=minute * 10))
        self.assertTrue(builder.is_ready)

        # Advance the current minute, then deliver a distinct older sequence
        # from that same minute. It must refine OHLCV, not invalidate the chain.
        latest = builder.add_trade(self.trade(124, second=40, price=110,
                                              quantity=2, sequence=1242))
        self.assertTrue(latest["accepted"])
        late = builder.add_trade(self.trade(124, second=5, price=90,
                                             quantity=3, sequence=1241))
        self.assertTrue(late["accepted"])
        self.assertTrue(late["candle_only"])
        self.assertFalse(late["gap_detected"])
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.last_sequence, 1242)
        self.assertEqual(builder.current["open"], 90.0)
        self.assertEqual(builder.current["high"], 110.0)
        self.assertEqual(builder.current["low"], 90.0)
        self.assertEqual(builder.current["close"], 110.0)
        self.assertEqual(builder.current["volume"], 7.0)

        replay = builder.add_trade(self.trade(124, second=6, price=91,
                                               quantity=3, sequence=1241))
        self.assertFalse(replay["accepted"])
        self.assertEqual(replay["reason"], "duplicate_sequence")
        self.assertTrue(builder.is_ready)

    def test_out_of_order_trade_invalidates_analysis_but_retains_verified_history(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute, second=30))
        self.assertTrue(builder.is_ready)
        retained_before = len(builder.closed)

        late = builder.add_trade(self.trade(124, second=10))
        self.assertFalse(late["accepted"])
        self.assertEqual(late["reason"], "out_of_order")
        self.assertTrue(late["gap_detected"])
        self.assertFalse(late["risk_gap_detected"])
        self.assertFalse(builder.is_ready)
        self.assertIsNone(builder.current)
        self.assertEqual(len(builder.closed), retained_before)
        self.assertTrue(builder.status()["fresh_contiguous_required"])

        resumed = builder.add_trade(self.trade(124, second=40))
        self.assertTrue(resumed["accepted"])
        self.assertFalse(resumed["gap_detected"])
        self.assertFalse(builder.is_ready)
        for minute in range(125, 149):
            builder.add_trade(self.trade(minute, second=30))
        self.assertTrue(builder.is_ready)

    def test_gap_clears_warmup_history(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100))
        result = builder.add_trade(self.trade(102))
        self.assertTrue(result["gap_detected"])
        self.assertEqual(builder.status()["closed_candles"], 0)
        self.assertEqual(builder.status()["gaps"], 1)
        self.assertFalse(builder.is_ready)

    def test_five_closed_candles_enable_monitoring_but_not_analysis(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 107):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.monitor_ready)
        self.assertFalse(builder.is_ready)
        self.assertEqual(builder.status()["analysis_required_candles"], 23)

    def test_preliminary_trend_after_five_candles_is_not_a_trade_signal(self):
        builder = TradeCandleBuilder("BTC_USDT")
        self.assertIsNone(builder.preliminary_trend())
        for minute in range(100, 107):
            builder.add_trade(self.trade(minute, price=100 + minute))
        trend = builder.preliminary_trend()
        self.assertEqual(trend["trend"], "UP")
        self.assertEqual(trend["candles"], 5)
        self.assertIsNone(trend["signal"])
        self.assertFalse(trend["trade_allowed"])
        self.assertFalse(builder.is_ready)

    def test_analysis_requires_23_closed_and_one_forming_candle(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        self.assertEqual(len(builder.candles_for_analysis()), 24)

    # Include 23 fully observed closed candles after discarding the first partial bucket.
    def test_gap_prevents_false_contiguous_readiness(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        builder.add_trade(self.trade(126))
        self.assertFalse(builder.is_ready)
        self.assertEqual(len(builder.closed), 24)
        self.assertEqual(builder.status()["history_clear_count"], 0)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        self.assertEqual(builder.status()["contiguous_closed_candles"], 0)

    def test_midstream_timestamp_gap_retains_history_and_rewarms(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        original_closed = len(builder.closed)

        gap = builder.add_trade(self.trade(126))
        self.assertTrue(gap["accepted"])
        self.assertTrue(gap["gap_detected"])
        self.assertTrue(gap["risk_gap_detected"])
        self.assertEqual(len(builder.closed), original_closed + 1)
        self.assertEqual(builder.status()["history_clear_count"], 0)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        self.assertFalse(builder.is_ready)

        # Minute 126 is partial and is discarded. Only minutes 127 onward
        # count toward the new 23-closed-candle contiguous analysis window.
        builder.add_trade(self.trade(127))
        self.assertEqual(len(builder.closed), original_closed + 1)
        self.assertFalse(builder.is_ready)
        for minute in range(128, 151):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)
        self.assertEqual(builder.status()["history_clear_count"], 0)

    def test_adjacent_reconnect_reuses_closed_history_until_partial_rollover(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        forming_minute = builder.current["open_time"] // 60_000
        original_closed = len(builder.closed)

        builder.reset_after_reconnect()
        resumed = builder.add_trade(self.trade(forming_minute, second=20))
        self.assertTrue(resumed["accepted"])
        self.assertFalse(resumed["gap_detected"])
        self.assertTrue(builder.is_ready)
        self.assertEqual(
            analyze_klines(builder.candles_for_analysis())["closed_candles"], 23
        )

        # The interrupted minute is discarded at rollover. Only then does the
        # fresh contiguous warm-up begin with the next fully observed minute.
        builder.add_trade(self.trade(forming_minute + 1))
        self.assertEqual(len(builder.closed), original_closed)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(forming_minute + 2))
        self.assertEqual(len(builder.closed), original_closed + 1)
        self.assertFalse(builder.is_ready)
        # Old retained candles are separated by the discarded reconnect bar.
        # Wait until 23 fully observed candles exist after that boundary.
        for minute in range(forming_minute + 3, forming_minute + 25):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)
        self.assertEqual(builder.status()["history_clear_count"], 0)

    def test_reconnect_with_interrupted_forming_candle_and_next_minute_is_not_a_gap(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        original_count = len(builder.closed)
        forming_minute = builder.current["open_time"] // 60_000
        original_history_clears = builder.status()["history_clear_count"]

        builder.reset_after_reconnect()
        # The socket returns in the next minute. The interrupted forming
        # minute is partial, but no complete minute was missed.
        resumed = builder.add_trade(self.trade(forming_minute + 1, second=2))
        self.assertTrue(resumed["accepted"])
        self.assertFalse(resumed["gap_detected"])
        self.assertFalse(resumed["risk_gap_detected"])
        self.assertEqual(resumed["missing_minutes"], 0)
        self.assertEqual(len(builder.closed), original_count)
        self.assertEqual(builder.status()["history_clear_count"], original_history_clears)
        # Pre-reconnect closed bars remain visible as historical diagnostics,
        # but the interrupted minute means they cannot make the active analysis ready.
        self.assertEqual(builder.status()["usable_closed_candles"], original_count)
        self.assertFalse(builder.is_ready)

        # The first resumed bucket is partial and must be discarded at its
        # rollover; only the following fully observed minute joins the fresh tail.
        builder.add_trade(self.trade(forming_minute + 2, second=2))
        self.assertEqual(len(builder.closed), original_count)
        self.assertEqual(builder.status()["history_clear_count"], original_history_clears)
        self.assertEqual(builder.status()["usable_closed_candles"], 0)
        builder.add_trade(self.trade(forming_minute + 3, second=2))
        self.assertEqual(len(builder.closed), original_count + 1)
        self.assertEqual(builder.status()["usable_closed_candles"], 1)
        self.assertFalse(builder.is_ready)

    def test_long_reconnect_gap_retains_history_but_requires_23_fresh_candles(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        original_count = len(builder.closed)

        builder.reset_after_reconnect()
        resumed = builder.add_trade(self.trade(169, second=2))
        self.assertTrue(resumed["accepted"])
        self.assertTrue(resumed["gap_detected"])
        self.assertTrue(resumed["risk_gap_detected"])
        self.assertEqual(resumed["missing_minutes"], 45)
        self.assertEqual(len(builder.closed), original_count)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        self.assertEqual(builder.status()["usable_closed_candles"], 0)
        self.assertEqual(len(builder.candles_for_analysis()), 1)
        self.assertFalse(builder.is_ready)
        self.assertEqual(
            builder.status()["last_reset_reason"],
            "confirmed_reconnect_gap_history_retained",
        )

        # The first resumed minute is partial and is discarded, but the
        # verified pre-gap history remains available for diagnostics.
        builder.add_trade(self.trade(170))
        self.assertEqual(len(builder.closed), original_count)
        self.assertEqual(builder.status()["usable_closed_candles"], 0)
        builder.add_trade(self.trade(171))
        self.assertEqual(len(builder.closed), original_count + 1)
        self.assertEqual(builder.status()["usable_closed_candles"], 1)
        self.assertFalse(builder.is_ready)

        # Indicators see only the new contiguous segment, never pre-gap rows.
        for minute in range(172, 194):
            builder.add_trade(self.trade(minute))
        status = builder.status()
        self.assertEqual(status["closed_candles"], original_count + 23)
        self.assertEqual(status["contiguous_closed_candles"], 23)
        self.assertEqual(len(builder.candles_for_analysis()), 24)
        self.assertEqual(
            [row[0] for row in builder.candles_for_analysis()[:-1]],
            [minute * 60_000 for minute in range(170, 193)],
        )
        self.assertTrue(builder.is_ready)
        self.assertEqual(status["history_clear_count"], 0)

    def test_reconnect_after_finalized_candle_preserves_history_until_continuity_check(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 126):
            builder.add_trade(self.trade(minute))
        self.assertEqual(len(builder.closed), 24)
        # Finalize the latest forming candle so the disconnect occurs between buckets.
        finalized = builder.finalize_due(127 * 60_000 + 30_000)
        self.assertTrue(finalized["finalized"])
        self.assertIsNone(builder.current)
        self.assertEqual(len(builder.closed), 25)

        builder.reset_after_reconnect()
        self.assertEqual(len(builder.closed), 25)
        self.assertEqual(
            builder.status()["last_reset_reason"],
            "reconnect_waiting_for_adjacent_bucket",
        )

        # An adjacent live bucket keeps the validated closed history available
        # while it forms; analyze_klines excludes the forming candle.
        resumed = builder.add_trade(self.trade(126, second=20))
        self.assertTrue(resumed["accepted"])
        self.assertFalse(resumed["gap_detected"])
        self.assertEqual(len(builder.closed), 25)
        self.assertTrue(builder.is_ready)
        self.assertEqual(
            analyze_klines(builder.candles_for_analysis())["closed_candles"], 25
        )

        # The reconnect bucket is partial and is dropped at rollover. The next
        # fully observed bucket starts a new contiguous segment after that omission.
        rollover = builder.add_trade(self.trade(127, second=2))
        self.assertFalse(rollover["gap_detected"])
        self.assertEqual(len(builder.closed), 25)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(128, second=2))
        self.assertEqual(len(builder.closed), 26)
        self.assertFalse(builder.is_ready)
        for minute in range(129, 151):
            builder.add_trade(self.trade(minute, second=2))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)

    def test_reconnect_with_no_closed_history_does_not_stick_warmup_gate(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100))
        self.assertEqual(len(builder.closed), 0)

        builder.reset_after_reconnect()
        self.assertTrue(builder.status()["reconnect_warmup_pending"])

        # Resume in the same minute, then let the incomplete bucket close.
        builder.add_trade(self.trade(100, second=20))
        builder.add_trade(self.trade(101))
        status = builder.status()
        self.assertFalse(status["reconnect_warmup_pending"])
        self.assertFalse(builder.is_ready)
        self.assertEqual(status["partial_buckets_discarded"], 1)

        # A complete subsequent candle can now be accumulated normally.
        builder.add_trade(self.trade(102))
        self.assertEqual(len(builder.closed), 1)
        self.assertFalse(builder.status()["reconnect_warmup_pending"])

    def test_reconnect_reset_counters_explain_warmup_restarts(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100))
        builder.add_trade(self.trade(101))
        self.assertEqual(builder.status()["partial_buckets_discarded"], 1)

        builder.add_trade(self.trade(102))
        builder.reset_after_reconnect()
        self.assertEqual(builder.status()["reconnect_count"], 1)

        builder.add_trade(self.trade(102, second=20))
        builder.add_trade(self.trade(103))
        status = builder.status()
        self.assertEqual(status["partial_buckets_discarded"], 2)
        self.assertEqual(status["history_clear_count"], 0)
        self.assertEqual(status["last_reset_reason"], "reconnect_partial_bucket_discarded_history_retained")

    def test_late_trade_inside_forming_minute_refines_ohlcv_without_invalidating_warmup(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 126):
            builder.add_trade(self.trade(minute, second=10, price=100,
                                         sequence=minute))
        self.assertTrue(builder.is_ready)
        current = builder.current
        self.assertEqual(current["open_time"], 125 * 60_000)
        builder.add_trade(self.trade(125, second=30, price=110, quantity=2,
                                     sequence=126))
        last_timestamp = builder.last_timestamp_ms

        late = builder.add_trade(self.trade(125, second=5, price=90, quantity=3,
                                             sequence=127))
        self.assertTrue(late["accepted"])
        self.assertTrue(late["candle_only"])
        self.assertFalse(late["gap_detected"])
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.current["open"], 90)
        self.assertEqual(builder.current["high"], 110)
        self.assertEqual(builder.current["low"], 90)
        self.assertEqual(builder.current["close"], 110)
        self.assertEqual(builder.current["volume"], 7)
        self.assertEqual(builder.last_timestamp_ms, last_timestamp)
        self.assertEqual(builder.gaps, 0)

    def test_unsequenced_late_trade_inside_forming_minute_fails_closed(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 126):
            builder.add_trade(self.trade(minute, second=10, price=100,
                                         sequence=minute))
        self.assertTrue(builder.is_ready)
        late = builder.add_trade(self.trade(125, second=5, price=90))
        self.assertFalse(late["accepted"])
        self.assertEqual(late["reason"], "out_of_order")
        self.assertFalse(builder.is_ready)

    def test_late_trade_from_previous_minute_still_invalidates_warmup(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 126):
            builder.add_trade(self.trade(minute, second=10, price=100))
        self.assertTrue(builder.is_ready)
        late = builder.add_trade(self.trade(124, second=50, price=99))
        self.assertFalse(late["accepted"])
        self.assertEqual(late["reason"], "out_of_order")
        self.assertFalse(builder.is_ready)
        self.assertEqual(builder.status()["last_reset_reason"],
                         "out_of_order_trade_invalidated_warmup")

    def test_reconnect_rejects_replayed_older_tick_before_resuming_same_minute(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        last_timestamp = builder.last_timestamp_ms
        forming_minute = builder.current["open_time"] // 60_000

        builder.reset_after_reconnect()
        replay = builder.add_trade(self.trade(forming_minute, second=0))
        self.assertFalse(replay["accepted"])
        self.assertEqual(replay["reason"], "out_of_order")
        self.assertEqual(builder._resume_bucket, forming_minute * 60_000)
        self.assertEqual(builder.last_timestamp_ms, None)

        fresh = builder.add_trade(self.trade(forming_minute, second=2))
        self.assertTrue(fresh["accepted"])
        self.assertFalse(fresh["gap_detected"])
        self.assertGreater(builder.last_timestamp_ms, last_timestamp)
        self.assertTrue(builder.is_ready)

    def test_reconnect_rejects_equal_timestamp_replay_without_sequence_id(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, second=10, sequence=None))
        previous_timestamp = builder.last_timestamp_ms

        builder.reset_after_reconnect()
        replay = {
            "symbol": "BTC_USDT", "price": 101, "quantity": 3,
            "timestamp_ms": previous_timestamp,
        }
        result = builder.add_trade(replay)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "out_of_order")
        self.assertEqual(builder._resume_bucket, 100 * 60_000)
        self.assertIsNone(builder.current)

        fresh = {
            "symbol": "BTC_USDT", "price": 102, "quantity": 1,
            "timestamp_ms": previous_timestamp + 1,
        }
        accepted = builder.add_trade(fresh)
        self.assertTrue(accepted["accepted"])
        self.assertFalse(accepted["gap_detected"])
        self.assertEqual(builder.current["volume"], 1.0)

    def test_reconnect_at_adjacent_minute_boundary_restarts_contiguous_warmup(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        builder.reset_after_reconnect()

        result = builder.add_trade(self.trade(124, second=20))
        self.assertTrue(result["accepted"])
        self.assertFalse(result["gap_detected"])
        self.assertTrue(builder.is_ready)
        self.assertEqual(
            analyze_klines(builder.candles_for_analysis())["closed_candles"], 23
        )

        # Discard the partial reconnect bucket, then wait for one fully observed
        # post-reconnect candle before analysis becomes ready.
        builder.add_trade(self.trade(125))
        self.assertEqual(len(builder.closed), 23)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(126))
        self.assertEqual(len(builder.closed), 24)
        self.assertFalse(builder.is_ready)
        for minute in range(127, 149):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)

    def test_reconnect_with_one_missing_minute_retains_history_after_full_bar(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        builder.reset_after_reconnect()

        result = builder.add_trade(self.trade(126))
        self.assertTrue(result["accepted"])
        self.assertTrue(result["gap_detected"])
        self.assertFalse(result["risk_gap_detected"])
        self.assertEqual(result["missing_minutes"], 2)
        self.assertEqual(len(builder.closed), 23)
        self.assertFalse(builder.is_ready)
        # 126 was only partially observed; 127 is the first full new minute.
        builder.add_trade(self.trade(127))
        self.assertEqual(len(builder.closed), 23)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(128))
        self.assertEqual(len(builder.closed), 24)
        self.assertFalse(builder.is_ready)
        for minute in range(129, 151):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)
        analysis_rows = builder.candles_for_analysis()
        self.assertEqual(len(analysis_rows), 24)
        self.assertEqual(analysis_rows[0][0], 127 * 60_000)
        self.assertEqual(builder.status()["history_clear_count"], 0)

    def test_long_reconnect_gap_retains_history_but_invalidates_analysis(self):
        builder = TradeCandleBuilder("BTC_USDT")
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute))
        original_count = len(builder.closed)
        builder.reset_after_reconnect()
        result = builder.add_trade(self.trade(128))
        self.assertTrue(result["gap_detected"])
        self.assertTrue(result["risk_gap_detected"])
        self.assertEqual(result["missing_minutes"], 4)
        self.assertEqual(len(builder.closed), original_count)
        self.assertFalse(builder.is_ready)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        self.assertEqual(builder.status()["history_clear_count"], 0)
        self.assertEqual(
            builder.status()["last_reset_reason"],
            "confirmed_reconnect_gap_history_retained",
        )
        self.assertEqual(builder.status()["last_gap_missing_minutes"], 4)

    def test_hard_gap_reset_discards_all_warmup_data(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100))
        builder.add_trade(self.trade(101))
        self.assertEqual(len(builder.closed), 0)
        builder.reset_after_gap()
        self.assertEqual(len(builder.closed), 0)
        self.assertIsNone(builder.current)
        self.assertFalse(builder.is_ready)

    def test_restored_cache_is_usable_while_adjacent_forming_bucket_is_excluded(self):
        builder = TradeCandleBuilder("BTC_USDT")
        rows = [[minute * 60_000, 100, 102, 99, 101, 4]
                for minute in range(100, 123)]
        self.assertEqual(builder.restore_closed_candles(rows), 23)
        self.assertFalse(builder.is_ready)

        # The first live bucket is partial, but it is adjacent to the restored
        # closed history and is excluded from analysis as the final row.
        result = builder.add_trade(self.trade(123, second=2))
        self.assertTrue(result["accepted"])
        self.assertFalse(result["gap_detected"])
        self.assertTrue(builder.is_ready)
        self.assertEqual(len(builder.closed), 23)
        technical = analyze_klines(builder.candles_for_analysis())
        self.assertEqual(technical["closed_candles"], 23)

        rollover = builder.add_trade(self.trade(124, second=2))
        self.assertFalse(rollover["gap_detected"])
        self.assertEqual(len(builder.closed), 23)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(125, second=2))
        self.assertEqual(len(builder.closed), 24)
        self.assertFalse(builder.is_ready)
        for minute in range(126, 148):
            builder.add_trade(self.trade(minute, second=2))
        self.assertTrue(builder.is_ready)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        analysis_rows = builder.candles_for_analysis()
        self.assertEqual(len(analysis_rows), 24)
        self.assertEqual(analysis_rows[0][0], 124 * 60_000)
        self.assertEqual(builder.status()["history_clear_count"], 0)

    def test_restored_23_closed_candles_are_ready_on_adjacent_live_resume(self):
        builder = TradeCandleBuilder("BTC_USDT")
        rows = []
        for minute in range(100, 123):
            rows.append([minute * 60_000, 100.0, 101.0, 99.0, 100.5, 10.0])
        self.assertEqual(builder.restore_closed_candles(rows), 23)

        # The first live bucket is forming and may be partial, but the analyzer
        # excludes its final row. The 23 archived closed bars remain contiguous.
        resumed = builder.add_trade(self.trade(123, second=5, price=101.0))
        self.assertTrue(resumed["accepted"])
        self.assertFalse(resumed["gap_detected"])
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["usable_closed_candles"], 23)
        analysis = analyze_klines(builder.candles_for_analysis())
        self.assertEqual(analysis["closed_candles"], 23)

        # Never promote the partially observed resume bucket to a closed bar.
        # At its rollover, the next full candle starts a new contiguous warm-up.
        builder.add_trade(self.trade(124, second=5, price=101.5))
        self.assertFalse(builder.is_ready)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        self.assertEqual(builder.status()["usable_closed_candles"], 0)

    def test_restores_a_single_closed_candle_and_discards_first_partial_bucket(self):
        builder = TradeCandleBuilder("BTC_USDT")
        row = [[100 * 60_000, 100, 102, 99, 101, 4]]
        self.assertEqual(builder.restore_closed_candles(row), 1)
        first = builder.add_trade(self.trade(101, second=2))
        self.assertTrue(first["accepted"])
        self.assertFalse(first["gap_detected"])
        self.assertEqual(len(builder.closed), 1)
        rollover = builder.add_trade(self.trade(102, second=2))
        self.assertFalse(rollover["gap_detected"])
        self.assertEqual(len(builder.closed), 1)
        self.assertEqual(builder.status()["history_clear_count"], 0)
        builder.add_trade(self.trade(103, second=2))
        self.assertEqual(len(builder.closed), 2)
        self.assertEqual(builder.status()["history_clear_count"], 0)

    def test_restored_cache_survives_one_missing_minute_but_waits_for_full_bar(self):
        builder = TradeCandleBuilder("BTC_USDT")
        rows = [[minute * 60_000, 100, 102, 99, 101, 4]
                for minute in range(100, 123)]
        builder.restore_closed_candles(rows)
        result = builder.add_trade(self.trade(124, second=2))
        self.assertTrue(result["accepted"])
        self.assertTrue(result["gap_detected"])
        self.assertEqual(len(builder.closed), 23)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(125))
        self.assertEqual(len(builder.closed), 23)
        self.assertFalse(builder.is_ready)
        builder.add_trade(self.trade(126))
        self.assertEqual(len(builder.closed), 24)
        self.assertFalse(builder.is_ready)
        for minute in range(127, 149):
            builder.add_trade(self.trade(minute))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)

    def test_restore_rejects_short_or_discontinuous_cache(self):
        builder = TradeCandleBuilder("BTC_USDT")
        with self.assertRaisesRegex(ValueError, "1"):
            builder.restore_closed_candles([])
        rows = [[minute * 60_000, 100, 102, 99, 101, 4]
                for minute in range(100, 121)]
        rows[10][0] += 60_000
        with self.assertRaisesRegex(ValueError, "gap"):
            builder.restore_closed_candles(rows)

    def test_restores_five_candle_cache_for_monitoring_but_not_analysis(self):
        builder = TradeCandleBuilder("BTC_USDT")
        rows = [[minute * 60_000, 100, 102, 99, 101, 4]
                for minute in range(100, 105)]
        self.assertEqual(builder.restore_closed_candles(rows), 5)
        self.assertTrue(builder.monitor_ready)
        self.assertFalse(builder.is_ready)
        trend = builder.preliminary_trend()
        self.assertIsNotNone(trend)
        self.assertFalse(trend["trade_allowed"])
        self.assertIsNone(trend["signal"])

    def test_watermark_finalizes_only_complete_bucket_after_lateness_grace(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, second=1))
        builder.add_trade(self.trade(101, second=1))
        due_at = 102 * 60_000 + 30_000

        early = builder.finalize_due(due_at - 1)
        self.assertFalse(early["finalized"])
        self.assertEqual(early["reason"], "watermark_not_due")
        closed = builder.finalize_due(due_at)
        self.assertTrue(closed["finalized"])
        self.assertEqual(closed["closed_open_time"], 101 * 60_000)
        self.assertIsNone(builder.current)
        self.assertEqual(builder.closed[-1][0], 101 * 60_000)

    def test_watermark_never_finalizes_initial_or_reconnect_partial_bucket(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, second=1))
        partial = builder.finalize_due(110 * 60_000)
        self.assertFalse(partial["finalized"])
        self.assertEqual(partial["reason"], "partial_or_reconnect_bucket")

        builder.add_trade(self.trade(101, second=1))
        builder.reset_after_reconnect()
        builder.add_trade(self.trade(101, second=20))
        reconnect_partial = builder.finalize_due(110 * 60_000)
        self.assertFalse(reconnect_partial["finalized"])
        self.assertEqual(reconnect_partial["reason"], "partial_or_reconnect_bucket")

    def test_late_trade_for_watermark_finalized_bucket_is_rejected(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, second=1))
        builder.add_trade(self.trade(101, second=1))
        builder.finalize_due(102 * 60_000 + 30_000)

        late = builder.add_trade(self.trade(101, second=50))
        self.assertFalse(late["accepted"])
        self.assertEqual(late["reason"], "late_after_finalization")
        self.assertEqual(builder.closed[-1][0], 101 * 60_000)

    def test_gap_after_watermark_finalization_retains_history_and_rewarms(self):
        builder = TradeCandleBuilder("BTC_USDT")
        # Build a mature closed history, then let the watermark finalize it.
        for minute in range(100, 125):
            builder.add_trade(self.trade(minute, second=1))
        self.assertGreaterEqual(len(builder.closed), 23)
        builder.finalize_due(126 * 60_000 + 30_000)
        retained = len(builder.closed)
        self.assertGreaterEqual(retained, 23)

        # One missing minute after finalization must not erase the archive.
        gap = builder.add_trade(self.trade(127, second=1))
        self.assertTrue(gap["accepted"])
        self.assertTrue(gap["gap_detected"])
        self.assertTrue(gap["risk_gap_detected"])
        self.assertEqual(len(builder.closed), retained)
        self.assertEqual(builder.status()["history_clear_count"], 0)
        self.assertTrue(builder.status()["fresh_contiguous_required"])
        self.assertFalse(builder.is_ready)
        self.assertEqual(builder.status()["last_reset_reason"],
                         "timestamp_gap_after_finalization_history_retained")

        # The resumed bucket is partial. Start the new 23-bar run at the
        # following minute and never mix the pre-gap candles into its window.
        builder.add_trade(self.trade(128, second=1))
        self.assertEqual(len(builder.closed), retained)
        self.assertFalse(builder.is_ready)
        for minute in range(129, 152):
            builder.add_trade(self.trade(minute, second=1))
        self.assertTrue(builder.is_ready)
        self.assertEqual(builder.status()["contiguous_closed_candles"], 23)
        self.assertEqual(builder.status()["history_clear_count"], 0)

    def test_contiguous_trade_after_watermark_finalization_starts_new_forming_bucket(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, second=1))
        builder.add_trade(self.trade(101, second=1))
        builder.finalize_due(102 * 60_000 + 30_000)

        next_trade = builder.add_trade(self.trade(102, second=2))
        self.assertTrue(next_trade["accepted"])
        self.assertFalse(next_trade["gap_detected"])
        self.assertEqual(len(builder.closed), 1)
        self.assertEqual(builder.current["open_time"], 102 * 60_000)

    def test_invalid_builder_configuration(self):
        for symbol in ("BTCUSDT", "BTC/USDT", "BTC__USDT", ""):
            with self.subTest(symbol=symbol):
                with self.assertRaises(ValueError):
                    TradeCandleBuilder(symbol)
        with self.assertRaises(ValueError):
            TradeCandleBuilder("BTC_USDT", interval_ms=0)
        with self.assertRaises(ValueError):
            TradeCandleBuilder("BTC_USDT", max_candles=10)

    def test_noncontiguous_sequence_ids_are_not_assumed_to_mean_lost_trades(self):
        builder = TradeCandleBuilder("BTC_USDT")
        first = builder.add_trade(self.trade(100, second=10, sequence=100))
        later = builder.add_trade(self.trade(100, second=20, sequence=107))
        self.assertTrue(first["accepted"])
        self.assertTrue(later["accepted"])
        self.assertFalse(later["gap_detected"])
        self.assertEqual(builder.current["volume"], 4.0)
        self.assertEqual(builder.last_sequence, 107)

    def test_older_sequence_is_distinguished_from_exact_duplicate(self):
        builder = TradeCandleBuilder("BTC_USDT")
        self.assertTrue(builder.add_trade(self.trade(100, second=10, sequence=12))["accepted"])
        duplicate = builder.add_trade(self.trade(100, second=20, sequence=12))
        older = builder.add_trade(self.trade(100, second=30, sequence=11))
        self.assertEqual(duplicate["reason"], "duplicate_sequence")
        self.assertEqual(older["reason"], "older_sequence")
        self.assertEqual(builder.status()["rejection_reasons"], {
            "duplicate_sequence": 1, "older_sequence": 1
        })

    def test_rejection_reasons_are_counted_without_losing_total(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, second=20, sequence=9))
        builder.add_trade(self.trade(99, second=10, sequence=10))
        builder.add_trade(self.trade(100, second=30, sequence=9))
        status = builder.status()
        self.assertEqual(status["rejected_trades"], 2)
        self.assertEqual(status["rejection_reasons"], {
            "out_of_order": 1, "duplicate_sequence": 1
        })


    def test_volume_overflow_resets_all_candle_history_and_fails_closed(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.add_trade(self.trade(100, quantity=1e308))
        self.assertIsNotNone(builder.current)
        self.assertEqual(builder.current["volume"], 1e308)

        result = builder.add_trade(self.trade(100, second=2, quantity=1e308))
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "volume_overflow")
        self.assertIsNone(builder.current)
        self.assertEqual(len(builder.closed), 0)
        self.assertFalse(builder.is_ready)
        status = builder.status()
        self.assertEqual(status["gaps"], 1)
        self.assertEqual(status["history_clear_count"], 1)
        self.assertEqual(status["last_reset_reason"], "explicit_gap_reset")


    def test_status_exposes_exact_readiness_blockers(self):
        builder = TradeCandleBuilder("BTC_USDT")
        status = builder.status()
        self.assertFalse(status["ready"])
        self.assertIn("insufficient_contiguous_closed_candles",
                      status["ready_blockers"])
        self.assertIn("missing_forming_candle", status["ready_blockers"])
        self.assertIn("first_partial_candle_pending", status["ready_blockers"])
        self.assertIsNone(status["forming_open_time_ms"])
        self.assertIsNone(status["last_closed_open_time_ms"])

    def test_twenty_three_closed_bars_without_forming_bar_reports_only_forming_blocker(self):
        builder = TradeCandleBuilder("BTC_USDT")
        builder.closed.extend([
            [minute * 60_000, 100, 101, 99, 100, 1]
            for minute in range(100, 123)
        ])
        status = builder.status()
        self.assertEqual(status["contiguous_closed_candles"], 23)
        self.assertEqual(status["usable_closed_candles"], 23)
        self.assertFalse(status["ready"])
        self.assertIn("missing_forming_candle", status["ready_blockers"])
        self.assertNotIn("insufficient_contiguous_closed_candles",
                         status["ready_blockers"])


if __name__ == "__main__":
    unittest.main()
