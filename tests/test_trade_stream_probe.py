import json
import math
import time
import unittest

from trade_stream_probe import (MAX_MESSAGE_BYTES, MAX_TRADE_AGE_MS,
                                is_trade_timestamp_fresh, parse_trade_message,
                                MAX_FUTURE_TRADE_SKEW_MS)


class TradeStreamProbeTests(unittest.TestCase):
    def valid_trade(self):
        return {"trade": {"symbol": "AEVO_USDT", "price": "1.25",
                          "quantity": "4", "timestamp": 1700000000}}

    def parse_trade_with(self, field, value):
        payload = self.valid_trade()
        payload["trade"][field] = value
        return parse_trade_message(json.dumps(payload), "AEVO_USDT")

    def test_trade_timestamp_freshness_accepts_bounded_future_skew_and_rejects_stale_or_invalid_values(self):
        now_ms = 1_800_000_000_000
        self.assertTrue(is_trade_timestamp_fresh(now_ms, now_ms=now_ms))
        self.assertTrue(is_trade_timestamp_fresh(
            now_ms - MAX_TRADE_AGE_MS, now_ms=now_ms
        ))
        self.assertFalse(is_trade_timestamp_fresh(
            now_ms - MAX_TRADE_AGE_MS - 1, now_ms=now_ms
        ))
        self.assertTrue(is_trade_timestamp_fresh(now_ms + 336, now_ms=now_ms))
        self.assertTrue(is_trade_timestamp_fresh(
            now_ms + MAX_FUTURE_TRADE_SKEW_MS, now_ms=now_ms
        ))
        self.assertFalse(is_trade_timestamp_fresh(
            now_ms + MAX_FUTURE_TRADE_SKEW_MS + 1, now_ms=now_ms
        ))
        for value in (True, False, None, "1800000000000", 0, -1):
            with self.subTest(value=value):
                self.assertFalse(is_trade_timestamp_fresh(value, now_ms=now_ms))

    def test_trade_timestamp_freshness_rejects_invalid_clock_and_window(self):
        for now_ms, max_age_ms in ((True, 1000), (0, 1000),
                                   (1_800_000_000_000, True),
                                   (1_800_000_000_000, -1)):
            with self.subTest(now_ms=now_ms, max_age_ms=max_age_ms):
                self.assertFalse(is_trade_timestamp_fresh(
                    1_800_000_000_000, now_ms=now_ms, max_age_ms=max_age_ms
                ))

    def test_documented_trade_envelope_with_common_fields(self):
        result = parse_trade_message(json.dumps(self.valid_trade()), "AEVO_USDT")
        self.assertTrue(result["ok"])
        self.assertEqual(result["price"], 1.25)
        self.assertEqual(result["quantity"], 4.0)
        self.assertEqual(result["timestamp_ms"], 1700000000000)

    def test_valid_utf8_bytes_are_supported(self):
        raw = json.dumps(self.valid_trade()).encode("utf-8")
        self.assertTrue(parse_trade_message(raw, "AEVO_USDT")["ok"])

    def test_millisecond_timestamp_is_preserved(self):
        payload = {"trade": {"s": "AEVO_USDT", "p": "2",
                             "q": "3", "T": 1700000000123}}
        result = parse_trade_message(json.dumps(payload), "AEVO_USDT")
        self.assertTrue(result["ok"])
        self.assertEqual(result["timestamp_ms"], 1700000000123)

    def test_all_supported_field_aliases_are_accepted(self):
        payload = {"trade": {"symbol": "AEVO_USDT", "tradePrice": "1.5",
                             "amount": "2.5", "tradeTime": 1700000000}}
        self.assertTrue(parse_trade_message(json.dumps(payload), "AEVO_USDT")["ok"])

    def test_duplicate_json_keys_are_rejected(self):
        raw = '{"trade":{"symbol":"AEVO_USDT","price":"1","price":"2",'
        raw += '"quantity":"1","timestamp":"1700000000"}}'
        self.assertEqual(parse_trade_message(raw)["reason"], "invalid_json")

    def test_frames_without_trade_object_are_classified_as_non_trade_events(self):
        for raw in (
            '{"result":null,"id":1}',
            '{"type":"subscribed","symbol":"BTC_USDT"}',
            '{"event":"heartbeat"}',
        ):
            with self.subTest(raw=raw):
                result = parse_trade_message(raw, "BTC_USDT")
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], "non_trade_event")

    def test_present_but_non_object_trade_remains_schema_error(self):
        result = parse_trade_message('{"trade":[]}', "BTC_USDT")
        self.assertEqual(result["reason"], "missing_trade_object")

    def test_unrecognized_non_trade_frame_reports_its_keys(self):
        result = parse_trade_message(
            '{"channel":"market","payload":{"heartbeat":true}}', "BTC_USDT"
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "missing_trade_object")
        self.assertEqual(result["top_level_keys"], ["channel", "payload"])

    def test_invalid_expected_symbol_is_rejected_safely(self):
        for expected in (True, 123, [], "", "BTC/USDT", "BTC__USDT", "BTC USDT"):
            with self.subTest(expected=expected):
                self.assertEqual(parse_trade_message("{}", expected)["reason"],
                                 "invalid_expected_symbol")

    def test_unknown_schema_is_not_guessed(self):
        result = parse_trade_message(
            '{"trade":{"symbol":"AEVO_USDT","foo":"bar"}}', "AEVO_USDT"
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "trade_schema_unrecognized")

    def test_rejects_boolean_in_each_numeric_trade_field(self):
        for field in ("price", "quantity", "timestamp"):
            with self.subTest(field=field):
                self.assertFalse(self.parse_trade_with(field, True)["ok"])

    def test_rejects_false_boolean_in_each_numeric_trade_field(self):
        for field in ("price", "quantity", "timestamp"):
            with self.subTest(field=field):
                self.assertFalse(self.parse_trade_with(field, False)["ok"])

    def test_rejects_null_and_container_values_in_numeric_fields(self):
        invalid_values = (None, [], {}, [1], {"value": 1})
        for field in ("price", "quantity", "timestamp"):
            for value in invalid_values:
                with self.subTest(field=field, value=value):
                    self.assertFalse(self.parse_trade_with(field, value)["ok"])

    def test_rejects_zero_negative_nan_and_infinite_numeric_fields(self):
        invalid_values = (0, -1, "0", "-2.5", "NaN", "Infinity", "-Infinity")
        for field in ("price", "quantity", "timestamp"):
            for value in invalid_values:
                with self.subTest(field=field, value=value):
                    self.assertFalse(self.parse_trade_with(field, value)["ok"])

    def test_rejects_non_numeric_strings(self):
        for value in ("", " ", "abc", "1,25", "0x10"):
            with self.subTest(value=value):
                self.assertFalse(self.parse_trade_with("price", value)["ok"])

    def test_parses_observed_tabdeal_iso_timestamp_and_sequence_schema(self):
        payload = {"trade": {
            "symbol": "BTC_USDT", "price": "123.4", "amount": "0.01234",
            "sequence": 987654, "side_name": "BUY",
            "updated": "2026-11-17T03:49:14.123456Z",
        }}
        result = parse_trade_message(json.dumps(payload), "BTC_USDT")
        self.assertTrue(result["ok"])
        self.assertEqual(result["quantity"], 0.01234)
        self.assertEqual(result["sequence"], 987654)
        self.assertEqual(result["side_name"], "buy")
        self.assertEqual(result["timestamp_ms"], 1794887354123)

    def test_rejects_naive_iso_timestamp(self):
        payload = {"trade": {"symbol": "BTC_USDT", "price": "1",
                             "amount": "1", "updated": "2026-11-17T03:49:14"}}
        self.assertEqual(parse_trade_message(json.dumps(payload))["reason"],
                         "invalid_timestamp")

    def test_rejects_invalid_sequence_values(self):
        for sequence in (True, -1, 1.5, float("inf"), 10 ** 1000, "123"):
            payload = {"trade": {"symbol": "BTC_USDT", "price": "1",
                                 "amount": "1", "updated": "2026-11-17T03:49:14.123456Z",
                                 "sequence": sequence}}
            with self.subTest(sequence_type=type(sequence).__name__):
                self.assertEqual(parse_trade_message(json.dumps(payload))["reason"],
                                 "invalid_sequence")

    def test_rejects_timestamps_far_in_the_future(self):
        future_seconds = time.time() + 600
        self.assertEqual(self.parse_trade_with("timestamp", future_seconds)["reason"],
                         "invalid_timestamp")

    def test_rejects_invalid_trade_symbol_format(self):
        payload = {"trade": {"symbol": "BTC/USDT", "price": "1",
                             "quantity": "1", "timestamp": 1700000000}}
        self.assertEqual(parse_trade_message(json.dumps(payload))["reason"],
                         "invalid_symbol")

    def test_rejects_timestamp_that_overflows_millisecond_conversion(self):
        self.assertEqual(self.parse_trade_with("timestamp", "1e308")["reason"],
                         "invalid_timestamp")
        self.assertEqual(self.parse_trade_with("timestamp", "1e309")["reason"],
                         "invalid_timestamp")
        self.assertEqual(self.parse_trade_with("timestamp", "1e13")["reason"],
                         "invalid_timestamp")

    def test_rejects_invalid_utf8_bytes_without_raising(self):
        result = parse_trade_message(b'{"trade":\xff}')
        self.assertEqual(result, {"ok": False, "reason": "invalid_utf8"})

    def test_rejects_oversized_bytes_before_decode(self):
        result = parse_trade_message(b"x" * (MAX_MESSAGE_BYTES + 1))
        self.assertEqual(result, {"ok": False, "reason": "message_too_large"})

    def test_rejects_oversized_text(self):
        result = parse_trade_message(" " * (MAX_MESSAGE_BYTES + 1))
        self.assertEqual(result, {"ok": False, "reason": "message_too_large"})

    def test_rejects_lone_surrogate_text_without_raising(self):
        result = parse_trade_message('{"trade":"' + chr(0xD800) + '"}')
        self.assertEqual(result, {"ok": False, "reason": "invalid_utf8"})

    def test_rejects_non_string_message_types(self):
        for message in (None, 123, 1.5, {}, [], bytearray(b"{}")):
            with self.subTest(message_type=type(message).__name__):
                self.assertEqual(parse_trade_message(message)["reason"],
                                 "invalid_or_oversized_message")

    def test_rejects_invalid_json_and_non_object_json(self):
        for message in ("", "not json", "{", "null", "[]", '"text"', "123"):
            with self.subTest(message=message):
                result = parse_trade_message(message)
                self.assertFalse(result["ok"])

    def test_rejects_invalid_envelopes_and_symbol_mismatch(self):
        self.assertEqual(parse_trade_message('{"error":"Invalid params"}')["reason"],
                         "exchange_error")
        self.assertEqual(parse_trade_message('{"trade":[]}')["reason"],
                         "missing_trade_object")
        other = {"trade": {"symbol": "BTC_USDT", "price": "1",
                           "quantity": "1", "timestamp": "1700000000"}}
        self.assertEqual(parse_trade_message(json.dumps(other), "AEVO_USDT")["reason"],
                         "symbol_mismatch")

    def test_broadcast_parser_preserves_other_market_symbol_for_local_filtering(self):
        payload = {"trade": {"symbol": "ETH_USDT", "price": "100",
                             "quantity": "1", "timestamp": 1700000000}}
        result = parse_trade_message(json.dumps(payload))
        self.assertTrue(result["ok"])
        self.assertEqual(result["symbol"], "ETH_USDT")

    def test_broadcast_parser_rejects_trade_without_explicit_symbol(self):
        payload = {"trade": {"price": "100", "quantity": "1",
                             "timestamp": 1700000000}}
        result = parse_trade_message(json.dumps(payload))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "missing_symbol")

    def test_symbol_comparison_is_case_insensitive(self):
        payload = {"trade": {"symbol": "aevo_usdt", "price": "1",
                             "quantity": "1", "timestamp": 1700000000}}
        self.assertTrue(parse_trade_message(json.dumps(payload), "AEVO_USDT")["ok"])

    def test_broadcast_probe_sends_observed_plain_text_symbol_subscription(self):
        import sys
        import types
        from unittest.mock import patch
        from trade_stream_probe import probe_broadcast

        observed = {"sent": [], "trades": []}

        class FakeWebSocketApp:
            def __init__(self, url, **callbacks):
                self.callbacks = callbacks

            def send(self, payload):
                observed["sent"].append(payload)

            def close(self):
                return None

            def run_forever(self, **kwargs):
                self.callbacks["on_open"](self)
                message_with_sequence = json.dumps({
                    "trade": {
                        "symbol": "BTC_USDT",
                        "price": "90000",
                        "quantity": "0.01",
                        "timestamp": time.time(),
                        "sequence": 101,
                    }
                })
                message_without_sequence = json.dumps({
                    "trade": {
                        "symbol": "BTC_USDT",
                        "price": "90001",
                        "quantity": "0.02",
                        "timestamp": time.time(),
                    }
                })
                self.callbacks["on_message"](self, message_with_sequence)
                self.callbacks["on_message"](self, message_without_sequence)

        timeout_state = {"value": None}
        fake_module = types.SimpleNamespace(
            WebSocketApp=FakeWebSocketApp,
            getdefaulttimeout=lambda: timeout_state["value"],
            setdefaulttimeout=lambda value: timeout_state.__setitem__("value", value),
        )
        with patch.dict(sys.modules, {"websocket": fake_module}):
            result = probe_broadcast(
                symbol="BTC_USDT",
                timeout_seconds=1,
                on_trade=lambda trade: observed["trades"].append(trade),
            )

        self.assertTrue(result["connected"])
        self.assertEqual(result["valid_trades"], 2)
        self.assertEqual(result["sequence_present_trades"], 1)
        self.assertEqual(result["sequence_missing_trades"], 1)
        self.assertEqual(observed["sent"], ["BTC_USDT"])
        self.assertEqual(len(observed["trades"]), 2)
        self.assertIsNone(timeout_state["value"])

    def test_probe_rejects_malformed_symbol_and_timeout_before_network(self):
        from trade_stream_probe import probe_broadcast
        for symbol in ("_USDT", "AAA__USDT", "AAA-USDT", "USDT", "AAA_BTC",
                       "ÄAA_USDT", "AAA USDT", "A" * 40 + "_USDT"):
            with self.subTest(symbol=symbol):
                with self.assertRaises(ValueError):
                    probe_broadcast(symbol=symbol)
        for timeout in (True, 0, -1, float("inf"), "bad"):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    probe_broadcast(timeout_seconds=timeout)
        for max_messages in (True, 0, -1, 1.5, "100"):
            with self.subTest(max_messages=max_messages):
                with self.assertRaises(ValueError):
                    probe_broadcast(max_messages=max_messages)


    def test_soak_result_requires_full_observation_window(self):
        from tools.probe_tabdeal_futures_soak import soak_result_is_complete

        complete = {
            "connected": True, "elapsed_seconds": 1800.0,
            "valid_trades": 20, "messages": 25,
            "last_diagnostic": "ok",
        }
        self.assertTrue(soak_result_is_complete(complete, 1800))
        for elapsed in (0.0, 100.0, 1781.0, True, float("nan"), float("inf")):
            with self.subTest(elapsed=elapsed):
                result = dict(complete, elapsed_seconds=elapsed)
                self.assertFalse(soak_result_is_complete(result, 1800))

    def test_soak_result_rejects_disconnect_error_and_invalid_counts(self):
        from tools.probe_tabdeal_futures_soak import soak_result_is_complete

        base = {
            "connected": True, "elapsed_seconds": 1800.0,
            "valid_trades": 20, "messages": 25,
            "last_diagnostic": "ok",
        }
        invalid = (
            dict(base, connected=False),
            dict(base, last_diagnostic="websocket_error:ConnectionError"),
            dict(base, valid_trades=0),
            dict(base, valid_trades=True),
            dict(base, messages=1),
            dict(base, messages=True),
        )
        for result in invalid:
            with self.subTest(result=result):
                self.assertFalse(soak_result_is_complete(result, 1800))
        self.assertFalse(soak_result_is_complete(base, True))


if __name__ == "__main__":
    unittest.main()
