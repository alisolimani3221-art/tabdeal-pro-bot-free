import unittest
from unittest.mock import patch

from market_candles import TradeCandleBuilder
from server_candle_feed import ServerCandleFeed


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class ServerCandleFeedTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000_000
        self.last_closed = self.now - 60_000
        self.closed = []
        for index in range(23):
            stamp = self.now - (23 - index) * 60_000
            price = 100.0 + index
            self.closed.append({
                "open_time_ms": stamp,
                "open": price,
                "high": price + 1,
                "low": price - 1,
                "close": price + 0.5,
                "volume": 10.0,
            })
        self.forming = {
            "open_time_ms": self.now,
            "open": 123.5, "high": 125.0, "low": 123.0,
            "close": 124.5, "volume": 2.0,
            "first_trade_time_ms": self.now + 1_000,
            "last_trade_time_ms": self.now + 2_000,
            "partial": False,
        }
        self.readiness = {
            "symbol": "BTC_USDT", "interval": "1m",
            "required_closed_candles": 23,
            "contiguous_closed_candles": 23,
            "ready": True, "upstream_connected": True,
            "last_closed_open_time_ms": self.last_closed,
        }
        self.candles = {
            "symbol": "BTC_USDT", "interval": "1m",
            "candles": self.closed,
            "forming_candle": self.forming,
            "last_price": 124.5,
            "last_trade_time_ms": self.now + 2_000,
            "server_time_ms": self.now + 2_500,
            "upstream_connected": True,
        }
        self.requests = []
        self.get = self._get_snapshot
        self.builder = TradeCandleBuilder("BTC_USDT")
        self.feed = ServerCandleFeed(
            builder=self.builder, request_get=self.get,
            clock_ms=lambda: self.now + 2_500,
        )

    def _get_snapshot(self, url, **kwargs):
        self.requests.append((url, kwargs))
        payload = dict(self.readiness)
        payload.update(self.candles)
        return FakeResponse(payload)

    def test_installs_only_server_closed_history_and_server_forming_candle(self):
        state = self.feed.poll_once()
        self.assertTrue(state["ready"])
        self.assertTrue(state["server_only"])
        self.assertEqual(state["server_time_ms"], self.now + 2_500)
        self.assertEqual(state["closed_candles"], 23)
        self.assertEqual(self.builder.closed[-1][0], self.last_closed)
        self.assertEqual(self.builder.current["open_time"], self.now)
        self.assertEqual(self.builder.current["close"], 124.5)
        self.assertTrue(self.builder.is_ready)
        self.assertEqual(len(self.builder.candles_for_analysis()), 24)
        self.assertEqual(len(self.requests), 1)
        self.assertIn("/snapshot?interval=1m&limit=500", self.requests[0][0])
        self.assertEqual(self.requests[0][1]["timeout"], (5.0, 10.0))
        self.assertEqual(state["request_timeout_connect_seconds"], 5.0)
        self.assertEqual(state["request_timeout_read_seconds"], 10.0)
        self.assertIsNotNone(state["last_http_request_duration_ms"])

    def test_success_freshness_timestamp_is_recorded_after_slow_http_response(self):
        original_get = self.feed.request_get

        def delayed_get(url, **kwargs):
            response = original_get(url, **kwargs)
            self.now += 12_000
            return response

        self.feed.request_get = delayed_get
        state = self.feed.poll_once()

        self.assertTrue(state["ready"])
        self.assertEqual(state["last_success_ms"], self.now + 2_500)
        self.assertEqual(state["last_poll_duration_ms"], 12_000)

    def test_builder_and_health_snapshot_are_published_under_one_lock(self):
        original_set_health = self.feed._set_health
        lock_states = []

        def observe_set_health(values):
            lock_states.append(self.feed._lock._is_owned())
            return original_set_health(values)

        self.feed._set_health = observe_set_health
        ready = self.feed.poll_once()
        self.assertTrue(ready["ready"])

        def fail_request(*args, **kwargs):
            raise TimeoutError("server timeout")

        self.feed.request_get = fail_request
        failed = self.feed.poll_once()
        self.assertFalse(failed["ready"])
        self.assertEqual(lock_states, [True, True])

    def test_not_ready_server_keeps_validated_history_in_warmup_without_enabling_analysis(self):
        self.readiness["ready"] = False
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertTrue(state["upstream_connected"])
        self.assertIsNotNone(self.builder.current)
        self.assertEqual(state["closed_candles"], 23)
        self.assertEqual(state["worker_phase"], "warming_up")
        self.assertTrue(state["builder_ready"])
        self.assertIn("23/23", state["readiness_reason"])
        self.assertEqual(state["last_error"], "")

    # Partial snapshots warm the indicators only; the engine remains fail-closed.
    def test_partial_server_history_is_ingested_but_never_marked_ready(self):
        self.closed = self.closed[-12:]
        self.candles["candles"] = self.closed
        self.readiness["contiguous_closed_candles"] = 12
        self.readiness["ready"] = False
        self.last_closed = self.closed[-1]["open_time_ms"]
        self.readiness["last_closed_open_time_ms"] = self.last_closed
        self.forming["open_time_ms"] = self.last_closed + 60_000
        self.forming["first_trade_time_ms"] = self.forming["open_time_ms"] + 1_000
        self.forming["last_trade_time_ms"] = self.forming["open_time_ms"] + 2_000
        self.candles["last_trade_time_ms"] = self.forming["last_trade_time_ms"]
        self.candles["server_time_ms"] = self.forming["open_time_ms"] + 2_500
        self.candles["last_price"] = self.forming["close"]
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertTrue(state["upstream_connected"])
        self.assertEqual(state["closed_candles"], 12)
        self.assertEqual(state["contiguous_closed_candles"], 12)
        self.assertEqual(state["worker_phase"], "warming_up")
        self.assertEqual(self.builder.closed[-1][0], self.last_closed)
        self.assertIsNotNone(self.builder.current)
        self.assertIn("12/23", state["readiness_reason"])
        self.assertEqual(state["last_error"], "")
    
    def test_mismatched_forming_timestamp_is_rejected(self):
        self.forming["open_time_ms"] += 60_000
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIsNone(self.builder.current)
        self.assertIn("not adjacent", state["last_error"])

    def test_stale_server_mark_is_rejected(self):
        self.forming["first_trade_time_ms"] = self.now + 1_000
        self.forming["last_trade_time_ms"] = self.now + 1_000
        self.candles["last_trade_time_ms"] = self.now + 1_000
        self.candles["server_time_ms"] = self.now + 59_000
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIsNone(self.builder.current)
        self.assertIn("stale or in the future", state["last_error"])

    def test_duplicate_closed_candle_timestamps_are_rejected(self):
        self.closed[7]["open_time_ms"] = self.closed[6]["open_time_ms"]
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("strictly ascending without duplicates", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_out_of_order_closed_candles_are_rejected(self):
        self.closed[4], self.closed[5] = self.closed[5], self.closed[4]
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("strictly ascending without duplicates", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_current_bucket_is_never_accepted_as_closed_history(self):
        self.closed[-1]["open_time_ms"] = self.now
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("unclosed candle", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_forming_trade_timestamps_must_belong_to_forming_minute(self):
        self.forming["first_trade_time_ms"] = self.now - 1
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("outside its minute", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_payload_and_forming_last_trade_timestamps_must_match(self):
        self.candles["last_trade_time_ms"] += 1
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("disagrees with forming candle", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_atomic_snapshot_rejects_mismatched_history_watermark(self):
        self.readiness["last_closed_open_time_ms"] = self.last_closed - 60_000
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("last-closed timestamp disagrees", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_atomic_snapshot_with_only_19_candles_fails_closed_even_if_readiness_claims_23(self):
        self.candles["candles"] = self.closed[-19:]
        state = self.feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertIn("returned 19 validated closed candles", state["last_error"])
        self.assertIsNone(self.builder.current)

    def test_network_failure_never_uses_local_archive_as_fallback(self):
        def fail(*args, **kwargs):
            raise TimeoutError("server timeout")
        feed = ServerCandleFeed(
            builder=TradeCandleBuilder("BTC_USDT"),
            request_get=fail, clock_ms=lambda: self.now,
        )
        state = feed.poll_once()
        self.assertFalse(state["ready"])
        self.assertFalse(state["upstream_connected"])
        self.assertEqual(state["worker_phase"], "server_unavailable")
        self.assertIn("request_timeout_config=connect:5.0s/read:10.0s", state["last_error"])
        self.assertEqual(state["last_request_exception_type"], "TimeoutError")
        self.assertIsNotNone(state["last_http_request_duration_ms"])
        self.assertEqual(len(feed.builder.closed), 0)
        self.assertEqual(feed.builder.current, None)


if __name__ == "__main__":
    unittest.main()
