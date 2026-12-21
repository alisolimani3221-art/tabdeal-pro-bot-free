import time
import unittest
from unittest.mock import patch

import tabdeal_candle_endpoint_probe as probe


class FuturesHistoryProbeTests(unittest.TestCase):
    def contiguous_klines(self, count=23):
        current_bucket = int(time.time() * 1000) // 60000 * 60000
        start = current_bucket - count * 60000
        return [
            [start + index * 60000, "100", "102", "99", "101", "3.5"]
            for index in range(count)
        ]

    def test_accepts_only_contiguous_closed_minute_ohlcv(self):
        valid, reason, count = probe._valid_klines(self.contiguous_klines())
        self.assertTrue(valid)
        self.assertIn("contiguous closed 1m", reason)
        self.assertEqual(count, 23)

    def test_rejects_gapped_or_duplicate_candle_history(self):
        rows = self.contiguous_klines()
        for index in range(10, len(rows)):
            rows[index][0] += 60000
        valid, reason, _ = probe._valid_klines(rows)
        self.assertFalse(valid)
        self.assertIn("gap", reason)

        rows = self.contiguous_klines()
        rows[10][0] = rows[9][0]
        valid, reason, _ = probe._valid_klines(rows)
        self.assertFalse(valid)
        self.assertIn("duplicate", reason)

    def test_validates_public_trade_rows_without_accepting_bad_values(self):
        valid, reason, count = probe._valid_trade_rows([
            {"price": "100.5", "qty": "0.2", "time": 1800000000000},
            {"price": "NaN", "qty": "1", "time": 1800000000001},
        ])
        self.assertTrue(valid)
        self.assertIn("1 trade rows", reason)
        self.assertEqual(count, 2)

    def test_probe_is_bounded_and_read_only(self):
        with self.assertRaises(ValueError):
            probe.probe(timeout=6)
        with self.assertRaises(ValueError):
            probe.probe(timeout=0)

        klines = self.contiguous_klines()

        fake_context = object()

        def fake_request(url, timeout, ssl_context):
            self.assertLessEqual(timeout, 5)
            self.assertIs(ssl_context, fake_context)
            if "/klines?" in url:
                return 200, klines, ""
            return 404, None, "not found"

        with patch.object(probe, "_verified_ssl_context", return_value=fake_context) as tls_context, \
             patch.object(probe, "_request", side_effect=fake_request) as request:
            report = probe.probe(timeout=1)
        tls_context.assert_called_once_with()
        self.assertEqual(request.call_count, 20)
        self.assertEqual(report["status"], "validated_public_klines")
        self.assertFalse(report["live_orders"])
        self.assertEqual(
            sum(1 for row in report["results"] if row["valid"] and row["kind"] == "candle"),
            4,
        )


if __name__ == "__main__":
    unittest.main()
