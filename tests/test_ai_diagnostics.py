import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ai_diagnostics import (APP_VERSION, build_ai_diagnostic_context,
                             build_worker_status_line)


class AIDiagnosticContextTests(unittest.TestCase):
    def test_context_reports_current_app_version(self):
        context = build_ai_diagnostic_context(SimpleNamespace())
        self.assertRegex(APP_VERSION, r"^\d+\.\d+$")
        self.assertEqual(context["app_version"], APP_VERSION)

    def test_context_is_allow_listed_and_excludes_account_data(self):
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            last_diagnostic_results={
                "market_ping": "OK",
                "depth_http": 200,
                "api_secret": "MUST_NOT_LEAK",
                "balance": "MUST_NOT_LEAK",
                "orders": ["MUST_NOT_LEAK"],
            },
            last_market_snapshot={
                "symbol": "BTC_USDT",
                "best_bid": 100,
                "best_ask": 101,
                "api_key": "MUST_NOT_LEAK",
                "account": {"balance": 99},
            },
            latest_technical_analysis={"rsi14": 52, "signal": "neutral",
                                       "private_token": "MUST_NOT_LEAK"},
            account_summary=SimpleNamespace(text="MUST_NOT_LEAK"),
            last_diagnostic_time="2026-11-21 19:00",
            auto_worker_status="idle",
            auto_worker_status_time="19:00",
        )
        context = build_ai_diagnostic_context(app)
        rendered = repr(context)
        self.assertEqual(context["diagnostics"]["market_ping"], "OK")
        self.assertEqual(context["market_snapshot"]["best_bid"], 100)
        self.assertEqual(context["technical_analysis"]["rsi14"], 52)
        self.assertEqual(context["access_mode"], "read_only")
        self.assertNotIn("MUST_NOT_LEAK", rendered)
        self.assertNotIn("api_secret", rendered)
        self.assertNotIn("account_summary", rendered)

    def test_context_bounds_lists_and_strings(self):
        app = SimpleNamespace(
            current_symbol="X" * 100,
            last_diagnostic_results={"market_error": "E" * 900},
            last_market_snapshot={"bids": [[100, 2]] * 20},
        )
        context = build_ai_diagnostic_context(app)
        self.assertEqual(len(context["selected_symbol"]), 40)
        self.assertEqual(len(context["diagnostics"]["market_error"]), 500)
        self.assertEqual(len(context["market_snapshot"]["bids"]), 10)
        self.assertEqual(context["market_snapshot"]["bids"][0], [100, 2])


    def test_read_only_worker_health_is_independent_of_paper_safety_gate(self):
        worker = Mock()
        worker.status.return_value = {
            "worker_phase": "connected_waiting_for_trade",
            "websocket_connected": True,
            "received_messages": 17,
            "last_message_received_at_ms": 1800000000000,
            "websocket_ping_received": 2,
            "websocket_pong_received": 3,
            "last_ping_received_at_ms": 1799999999000,
            "last_pong_received_at_ms": 1799999999500,
            "valid_market_trades": 12,
            "last_valid_trade_at_ms": 1800000000000,
            "closed_candles": 27,
            "builder_contiguous_closed_candles": 2,
            "builder_analysis_usable_closed_candles": 2,
            "builder_fresh_contiguous_required": True,
            "builder_discard_next_close": False,
            "builder_forming_adjacent": True,
            "builder_ready": False,
            "builder_ready_blockers": ["insufficient_contiguous_closed_candles"],
            "durable_candle_count": 27,
            "last_error": "",
        }
        thread = Mock()
        thread.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=None,
            auto_health={"worker_phase": "blocked_by_safety"},
            read_only_market_data_worker=worker,
            read_only_market_data_thread=thread,
        )
        context = build_ai_diagnostic_context(app)
        self.assertEqual(context["engine"]["health"]["health_state"], "BLOCKED_BY_SAFETY")
        data = context["read_only_market_data"]
        self.assertEqual(data["state"], "CONNECTED")
        self.assertTrue(data["websocket_connected"])
        self.assertEqual(data["valid_market_trades"], 12)
        self.assertEqual(data["websocket_ping_received"], 2)
        self.assertEqual(data["websocket_pong_received"], 3)
        self.assertEqual(data["last_pong_received_at_ms"], 1799999999500)
        self.assertEqual(data["last_valid_trade_at_ms"], 1800000000000)
        self.assertEqual(data["builder_contiguous_closed_candles"], 2)
        self.assertEqual(data["builder_analysis_usable_closed_candles"], 2)
        self.assertEqual(data["builder_ready_blockers"], ["insufficient_contiguous_closed_candles"])
        self.assertTrue(data["builder_fresh_contiguous_required"])
        from ai_diagnostics import build_engine_health_report_lines
        report = "\\n".join(build_engine_health_report_lines(app))
        self.assertIn("وضعیت پایش فقط داده: CONNECTED", report)
        self.assertIn("معاملات معتبر کارگر فقط داده: 12", report)
        self.assertIn("Ping دریافتی از سرور: 2", report)
        self.assertIn("Pong دریافتی از سرور: 3", report)
        self.assertIn("زمان آخرین Pong (میلی‌ثانیه): 1799999999500", report)
        self.assertIn("کندل‌های معتبر برای تحلیل پس از شکاف فقط داده: 2/۲۳", report)
        self.assertIn("مانع آمادگی کندل‌ساز فقط داده: insufficient_contiguous_closed_candles", report)

    def test_read_only_mode_reports_reused_paper_stream_as_shared_active(self):
        from ai_diagnostics import build_engine_health_report_lines
        paper_thread = Mock()
        paper_thread.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=paper_thread,
            current_symbol="BTC_USDT",
            auto_health={
                "websocket_connected": True,
                "worker_phase": "collecting_selected_symbol_candles",
                "received_messages": 212,
                "last_message_received_at_ms": 1800000000000,
                "message_callback_count": 212,
                "last_frame_length": 146,
                "last_frame_preview": "frame-preview",
                "last_frame_parse_result": "accepted",
                "last_subscription_sent_at_ms": 1800000000000,
                "last_subscription_symbols_sent": ["BTC_USDT", "ETH_USDT"],
                "connection_attempts": 2,
                "successful_connections": 2,
                "last_connected_at_ms": 1799999999000,
                "last_disconnect_at_ms": 1799999998000,
                "last_close_code": 1006,
                "last_close_reason": "network reset",
                "last_reconnect_delay_seconds": 1.5,
                "valid_market_trades": 204,
                "retained_closed_candle_count": 27,
                "per_symbol_health": {
                    "BTC_USDT": {
                        "builder": {
                            "contiguous_closed_candles": 1,
                            "usable_closed_candles": 1,
                            "fresh_contiguous_required": True,
                            "discard_next_close": False,
                            "forming_adjacent": True,
                            "has_forming_candle": True,
                            "forming_open_time_ms": 1799990000,
                            "last_trade_timestamp_ms": 1800000000,
                            "gaps": 12,
                            "reconnect_count": 19,
                            "history_clear_count": 2,
                            "last_history_clear_reason": "confirmed_gap",
                            "last_gap_missing_minutes": 14,
                            "partial_buckets_discarded": 3,
                            "last_reset_reason": "confirmed_reconnect_gap_history_retained",
                            "reconnect_check_pending": False,
                            "reconnect_warmup_pending": True,
                            "ready": False,
                            "ready_blockers": ["insufficient_contiguous_closed_candles"],
                        }
                    }
                },
                "durable_candle_count": 1917,
                "last_stream_error": "",
                "tls_trust_source": "certifi_plus_android_system",
                "tls_android_system_ca_count": 125,
                "tls_certificate_verification": "required",
                "tls_hostname_verification": True,
                "transport_route": "direct_no_proxy_retry",
            },
            read_only_shared_stream_mode=True,
            read_only_market_data_worker=None,
            read_only_market_data_thread=None,
        )
        data = build_ai_diagnostic_context(app)["read_only_market_data"]
        self.assertEqual(data["state"], "SHARED_STREAM_ACTIVE")
        self.assertEqual(data["source"], "shared_paper_market_stream")
        self.assertEqual(data["tls_trust_source"], "certifi_plus_android_system")
        self.assertEqual(data["tls_android_system_ca_count"], 125)
        self.assertEqual(data["transport_route"], "direct_no_proxy_retry")
        self.assertTrue(data["thread_alive"])
        self.assertTrue(data["websocket_connected"])
        self.assertEqual(data["received_messages"], 212)
        self.assertEqual(data["message_callback_count"], 212)
        self.assertEqual(data["last_frame_length"], 146)
        self.assertEqual(data["last_frame_preview"], "frame-preview")
        self.assertEqual(data["last_frame_parse_result"], "accepted")
        self.assertEqual(data["last_subscription_sent_at_ms"], 1800000000000)
        self.assertEqual(data["last_subscription_symbols_sent"], ["BTC_USDT", "ETH_USDT"])
        self.assertEqual(data["connection_attempts"], 2)
        self.assertEqual(data["successful_connections"], 2)
        self.assertEqual(data["last_connected_at_ms"], 1799999999000)
        self.assertEqual(data["last_disconnect_at_ms"], 1799999998000)
        self.assertEqual(data["last_close_code"], 1006)
        self.assertEqual(data["last_close_reason"], "network reset")
        self.assertEqual(data["last_reconnect_delay_seconds"], 1.5)
        self.assertEqual(data["websocket_ping_received"], 0)
        self.assertEqual(data["websocket_pong_received"], 0)
        self.assertEqual(data["valid_market_trades"], 204)
        self.assertEqual(data["closed_candles"], 27)
        self.assertEqual(data["builder_analysis_usable_closed_candles"], 1)
        self.assertEqual(data["builder_contiguous_closed_candles"], 1)
        self.assertTrue(data["builder_fresh_contiguous_required"])
        self.assertEqual(data["builder_gaps"], 12)
        self.assertEqual(data["builder_reconnect_count"], 19)
        self.assertTrue(data["builder_has_forming_candle"])
        self.assertEqual(data["builder_forming_open_time_ms"], 1799990000)
        self.assertEqual(data["builder_last_trade_timestamp_ms"], 1800000000)
        self.assertTrue(data["builder_reconnect_warmup_pending"])
        self.assertEqual(data["builder_last_reset_reason"], "confirmed_reconnect_gap_history_retained")
        self.assertEqual(data["durable_candle_count"], 1917)
        report = "\\n".join(build_engine_health_report_lines(app))
        self.assertIn("وضعیت پایش فقط داده: SHARED_STREAM_ACTIVE", report)
        self.assertIn("معاملات معتبر کارگر فقط داده: 204", report)
        self.assertIn("تعداد ورود به callback پیام خام: 212", report)
        self.assertIn("طول آخرین فریم خام: 146", report)
        self.assertIn("نتیجه پردازش آخرین فریم: accepted", report)
        self.assertIn("نمادهای ارسال‌شده برای اشتراک: BTC_USDT,ETH_USDT", report)

    def test_delegated_worker_reports_coordinator_candle_builder_not_idle_local_builder(self):
        import time
        from ai_diagnostics import build_ai_diagnostic_context
        paper_thread = Mock()
        paper_thread.is_alive.return_value = True
        data_worker = Mock()
        data_worker.status.return_value = {
            "worker_phase": "connected_waiting_for_trade",
            "websocket_connected": True,
            "received_messages": 100,
            "valid_market_trades": 80,
            "closed_candles": 45,
            "builder_contiguous_closed_candles": 0,
            "builder_analysis_usable_closed_candles": 45,
            "builder_ready": False,
            "builder_ready_blockers": [
                "missing_forming_candle",
                "reconnect_continuity_check_pending",
            ],
            "durable_candle_count": 3983,
            "last_finalize_reason": "external_consumer_owns_builder",
        }
        data_thread = Mock()
        data_thread.is_alive.return_value = True
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            auto_trader_thread=paper_thread,
            read_only_market_data_worker=data_worker,
            read_only_market_data_thread=data_thread,
            auto_health={
                "websocket_connected": True,
                "worker_phase": "collecting_one_minute_history",
                "last_selected_symbol_trade_at": time.monotonic(),
                "candle_count": 14,
                "retained_closed_candle_count": 69,
                "durable_candle_count": 4007,
                "analysis_required_candles": 23,
                "per_symbol_health": {
                    "BTC_USDT": {
                        "market_history_ready": False,
                        "timeframe_closed_candles": {"1": 14},
                        "builder": {
                            "contiguous_closed_candles": 14,
                            "usable_closed_candles": 14,
                            "ready": False,
                            "has_forming_candle": True,
                            "forming_adjacent": True,
                            "fresh_contiguous_required": False,
                            "discard_next_close": False,
                            "ready_blockers": ["insufficient_contiguous_closed_candles"],
                            "gaps": 0,
                            "reconnect_count": 3,
                            "history_clear_count": 0,
                            "partial_buckets_discarded": 2,
                            "last_reset_reason": "reconnect_partial_bucket_discarded_history_retained",
                            "reconnect_check_pending": False,
                            "reconnect_warmup_pending": False,
                        },
                    }
                },
            },
        )
        data = build_ai_diagnostic_context(app)["read_only_market_data"]
        self.assertEqual(data["candle_source"], "paper_coordinator_shared_builder")
        self.assertEqual(data["builder_contiguous_closed_candles"], 14)
        self.assertEqual(data["builder_analysis_usable_closed_candles"], 14)
        self.assertTrue(data["builder_has_forming_candle"])
        self.assertTrue(data["builder_forming_adjacent"])
        self.assertEqual(data["builder_ready_blockers"], [
            "insufficient_contiguous_closed_candles"
        ])
        self.assertEqual(data["closed_candles"], 69)
        self.assertEqual(data["durable_candle_count"], 4007)
        self.assertEqual(data["last_finalize_reason"], "external_consumer_owns_builder")

    def test_read_only_worker_not_started_is_explicit(self):
        context = build_ai_diagnostic_context(SimpleNamespace())
        self.assertEqual(
            context["read_only_market_data"]["state"], "NOT_STARTED"
        )
        from ai_diagnostics import build_engine_health_report_lines
        report = "\\n".join(build_engine_health_report_lines(SimpleNamespace()))
        self.assertIn("وضعیت پایش فقط داده: NOT_STARTED", report)

    def test_thread_alive_without_socket_is_not_healthy(self):
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(auto_trader_thread=worker, auto_health={})
        health = build_ai_diagnostic_context(app)["engine"]["health"]
        self.assertTrue(health["thread_alive"])
        self.assertEqual(health["health_state"], "CONNECTING_OR_DISCONNECTED")

    def test_connected_but_no_selected_symbol_trade_is_waiting(self):
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={"websocket_connected": True, "worker_phase": "connected_waiting_for_trade",
                         "valid_market_trades": 8},
        )
        health = build_ai_diagnostic_context(app)["engine"]["health"]
        self.assertEqual(health["health_state"], "WAITING_FOR_SELECTED_SYMBOL_TRADE")

    def test_selected_symbol_stale_data_is_not_active(self):
        import time
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={"websocket_connected": True,
                         "last_selected_symbol_trade_at": time.monotonic() - 40,
                         "builder_ready": True, "last_scan_at": time.monotonic()},
        )
        health = build_ai_diagnostic_context(app)["engine"]["health"]
        self.assertEqual(health["health_state"], "SELECTED_SYMBOL_STALE")

    def test_builder_warmup_and_first_scan_are_distinguished(self):
        import time
        worker = Mock()
        worker.is_alive.return_value = True
        now = time.monotonic()
        base = {"websocket_connected": True, "last_selected_symbol_trade_at": now}
        warming = SimpleNamespace(auto_trader_thread=worker,
                                  auto_health=dict(base, builder_ready=False))
        self.assertEqual(
            build_ai_diagnostic_context(warming)["engine"]["health"]["health_state"],
            "WARMING_UP",
        )
        ready = SimpleNamespace(auto_trader_thread=worker,
                                auto_health=dict(base, builder_ready=True))
        self.assertEqual(
            build_ai_diagnostic_context(ready)["engine"]["health"]["health_state"],
            "WAITING_FOR_FIRST_SCAN",
        )

    def test_active_requires_fresh_symbol_trade_builder_and_scan(self):
        import time
        worker = Mock()
        worker.is_alive.return_value = True
        now = time.monotonic()
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={"websocket_connected": True,
                         "last_selected_symbol_trade_at": now,
                         "builder_ready": True, "last_scan_at": now},
        )
        self.assertEqual(
            build_ai_diagnostic_context(app)["engine"]["health"]["health_state"],
            "ACTIVE",
        )

    def test_safety_gate_block_is_not_misreported_as_worker_crash(self):
        app = SimpleNamespace(
            auto_trader_thread=None,
            auto_health={"worker_phase": "blocked_by_safety",
                         "last_stream_error": "PaperRunnerGateError"},
        )
        health = build_ai_diagnostic_context(app)["engine"]["health"]
        self.assertEqual(health["health_state"], "BLOCKED_BY_SAFETY")
        self.assertEqual(health["last_stream_error"], "PaperRunnerGateError")

    def test_engine_report_includes_read_only_last_entry_diagnostics(self):
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={
                "worker_phase": "server_only_scanning",
                "server_only": True,
                "upstream_connected": True,
                "builder_ready": True,
                "ready": True,
                "candle_count": 40,
                "last_entry_signal": "BULLISH",
                "last_entry_sma10": 101.2,
                "last_entry_sma20": 100.8,
                "last_entry_rsi14": 61.5,
                "last_entry_atr14": 0.9,
                "last_entry_zone_type": "DEMAND",
                "last_entry_zone_confirmed": True,
                "last_entry_zone_rejection": True,
                "last_entry_eligibility_reason": "روند و بازآزمایی تأیید شده",
                "last_entry_candidate_count": 1,
                "last_entry_risk_state": "سیگنال معتبر است",
                "last_entry_engine_halted": False,
                "last_entry_halt_reason": "",
                "last_entry_entries_paused": False,
                "last_entry_open_position": False,
                "last_entry_cash": 8.0,
                "last_entry_max_trade_loss_usdt": 1.0,
                "last_entry_daily_loss_limit_usdt": 3.0,
            },
            current_symbol="BTC_USDT",
        )
        rendered = "\\n".join(build_engine_health_report_lines(app))
        self.assertIn("آخرین سیگنال تحلیلی ۱m: BULLISH", rendered)
        self.assertIn("SMA10 / SMA20: 101.2/100.8", rendered)
        self.assertIn("RSI14 / ATR14: 61.5/0.9", rendered)
        self.assertIn("ناحیه ورود: نوع=DEMAND؛ تأیید=True؛ برگشت=True", rendered)
        self.assertIn("دلیل فنی پذیرش/رد سیگنال: روند و بازآزمایی تأیید شده", rendered)
        self.assertIn("نامزدهای معتبر پس از فیلتر استراتژی: 1", rendered)
        self.assertIn("نتیجه کنترل موتور/ریسک برای آخرین اسکن: سیگنال معتبر است", rendered)
        self.assertIn("وجه نقد مجازی / سقف زیان معامله / سقف زیان روزانه (USDT): 8.0/1.0/3.0", rendered)

    def test_engine_report_includes_server_snapshot_freshness_telemetry(self):
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={
                "worker_phase": "waiting_for_server_candles",
                "server_only": True,
                "server_snapshot_age_ms": 320,
                "server_snapshot_success_ms": 1798533859406,
                "server_snapshot_recent": True,
                "server_snapshot_ready": True,
                "server_snapshot_upstream_connected": True,
                "server_snapshot_poll_duration_ms": 12750,
            },
            current_symbol="BTC_USDT",
        )
        rendered = "\n".join(build_engine_health_report_lines(app))
        self.assertIn(
            "تازگی Snapshot سرور: age=320ms؛ تازه=True؛ آماده=True؛ upstream=True؛ مدت دریافت=12750ms",
            rendered,
        )
        self.assertIn("آخرین زمان موفقیت Snapshot سرور (ms): 1798533859406", rendered)

    def test_engine_health_report_exposes_actionable_stream_telemetry(self):
        from ai_diagnostics import build_engine_health_report_lines
        import time
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={
                "worker_phase": "connected_waiting_for_trade",
                "websocket_connected": True,
                "retry_attempt": 2,
                "reconnect_count": 3,
                "reconnect_partial_buckets_discarded": 2,
                "reconnect_history_clear_count": 1,
                "reconnect_last_reset_reason": "history_cleared_after_partial_bucket",
                "reconnect_last_gap_missing_minutes": 4,
                "reconnect_last_history_clear_reason": "confirmed_reconnect_gap",
                "duplicate_sequence_rejections": 4,
                "older_sequence_rejections": 5,
                "out_of_order_rejections": 6,
                "received_messages": 12,
                "valid_market_trades": 9,
                "selected_symbol_trade_count": 0,
                "connected_at": time.monotonic(),
                "last_stream_error": "",
                "subscribed_symbols": ["BTC_USDT", "BNB_USDT"],
                "candidate_symbols": ["BNB_USDT"],
                "recovered_position_symbol": "XRP_USDT",
                "recovered_position_symbol_verified": False,
                "subscription_selection_reason": "required_position_symbol_not_verified",
                "per_symbol_health": {
                    "BTC_USDT": {"builder": {
                        "closed_candles": 33,
                        "contiguous_closed_candles": 23,
                    }},
                    "BNB_USDT": {"builder": {
                        "closed_candles": 20,
                        "contiguous_closed_candles": 20,
                    }},
                },
            },
            current_symbol="BTC_USDT",
        )
        lines = build_engine_health_report_lines(app)
        rendered = "\\n".join(lines)
        self.assertIn("سلامت جریان معاملات: WAITING_FOR_SELECTED_SYMBOL_TRADE", rendered)
        self.assertIn("اتصال WebSocket: True", rendered)
        self.assertIn("تلاش اتصال مجدد متوالی: 2", rendered)
        self.assertIn("اتصال‌های مجدد در این اجرا: 3", rendered)
        self.assertIn("حذف کندل ناقص پس از اتصال مجدد: 2", rendered)
        self.assertIn("پاک‌سازی تاریخچه کندل: 1", rendered)
        self.assertIn("آخرین علت بازنشانی کندل: history_cleared_after_partial_bucket", rendered)
        self.assertIn("دقایق ازدست‌رفته در آخرین شکاف موتور اصلی: 4", rendered)
        self.assertIn("علت واقعی آخرین پاک‌سازی موتور اصلی: confirmed_reconnect_gap", rendered)
        self.assertIn("رد به‌علت sequence تکراری: 4", rendered)
        self.assertIn("رد به‌علت sequence قدیمی: 5", rendered)
        self.assertIn("رد به‌علت ترتیب زمانی: 6", rendered)
        self.assertIn("پیام‌های دریافتی: 12", rendered)
        self.assertIn("معاملات معتبر همه نمادها: 9", rendered)
        self.assertIn("معاملات معتبر نماد انتخابی: 0", rendered)
        self.assertIn("پیشرفت کندل‌های یک‌دقیقه‌ای نماد انتخابی: 1m: 23/23 (contiguous closed candles)", rendered)
        self.assertIn("پیشرفت کندل‌های یک‌دقیقه‌ای به تفکیک نماد: BNB_USDT 1m=20/23 | BTC_USDT 1m=23/23", rendered)
        self.assertIn("نمادهای تحت پایش موتور: BTC_USDT، BNB_USDT", rendered)
        self.assertIn("نماد موقعیت بازیابی‌شده: XRP_USDT", rendered)
        self.assertIn("تأیید نماد موقعیت در فهرست صرافی: False", rendered)
        self.assertIn("علت انتخاب/رد اشتراک نماد موقعیت: required_position_symbol_not_verified", rendered)
        self.assertIn("نمادهای دارای تصویر تحلیلی تازه: BNB_USDT", rendered)
        self.assertIn("آخرین خطای جریان: ندارد", rendered)

    def test_missing_contiguous_metadata_never_uses_archived_candle_total(self):
        import time
        from ai_diagnostics import _engine_health
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            auto_health={
                "websocket_connected": True,
                "last_selected_symbol_trade_at": time.monotonic(),
                "last_scan_at": time.monotonic(),
                "per_symbol_health": {
                    "BTC_USDT": {
                        "timeframe_closed_candles": {"1": 2300},
                        "builder": {
                            "closed_candles": 2300,
                            "usable_closed_candles": 2300,
                            "ready": False,
                            "ready_blockers": ["missing_contiguous_history_metadata"],
                        },
                    },
                },
            },
        )
        health = _engine_health(app, True)
        self.assertEqual(health["selected_symbol_contiguous_closed_candles"], 0)
        self.assertEqual(health["timeframe_history_progress"], "1m: 0/23 (contiguous closed candles)")
        self.assertEqual(health["per_symbol_candle_progress"], "BTC_USDT 1m=0/23")

    def test_report_distinguishes_contiguous_candles_from_retained_history(self):
        import time
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        now = time.monotonic()
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            auto_trader_thread=worker,
            auto_health={
                "websocket_connected": True,
                "worker_phase": "scanning",
                "last_selected_symbol_trade_at": now,
                "candle_count": 3,
                "retained_closed_candle_count": 32,
                "analysis_required_candles": 23,
                "per_symbol_health": {
                    "BTC_USDT": {
                        "market_history_ready": False,
                        "timeframe_closed_candles": {"1": 3, "5": 0, "15": 0},
                        "builder": {
                            "closed_candles": 32,
                            "contiguous_closed_candles": 3,
                            "usable_closed_candles": 3,
                            "has_forming_candle": True,
                            "forming_adjacent": True,
                            "ready": False,
                            "ready_blockers": ["insufficient_contiguous_closed_candles"],
                        },
                    }
                },
            },
        )
        report = "\\n".join(build_engine_health_report_lines(app))
        self.assertIn("کندل‌های پیوسته برای تحلیل: 3", report)
        self.assertIn("کندل‌های بستهٔ نگهداری‌شده در حافظه: 32", report)
        self.assertIn("پیشرفت کندل‌های یک‌دقیقه‌ای نماد انتخابی: 1m: 3/23", report)
        self.assertIn("کندل‌های باقی‌مانده تا تحلیل: 20", report)

    def test_engine_report_includes_read_only_trade_exit_audit(self):
        from ai_diagnostics import build_engine_health_report_lines
        engine = SimpleNamespace(closed_trades=[
            {"net_pnl": -0.02, "reason": "STOP_LOSS", "side": "BULLISH",
             "duration_seconds": 18.0, "exit_source": "LIVE_TICK_PROTECTION",
             "fees_entry": 0.001, "fees_exit": 0.001},
            {"net_pnl": 0.03, "reason": "TAKE_PROFIT", "side": "BEARISH",
             "duration_seconds": 72.0, "exit_source": "ENGINE_RULE",
             "fees_entry": 0.001, "fees_exit": 0.001},
        ])
        rendered = "\\n".join(build_engine_health_report_lines(
            SimpleNamespace(auto_engine=engine)
        ))
        self.assertIn("ممیزی آخرین معاملات آزمایشی: 2 معامله معتبر از 2 بررسی‌شده", rendered)
        self.assertIn("نتیجه معاملات: برد=1 | باخت=1 | سربه‌سر=0", rendered)
        self.assertIn("میانگین زمان نگهداری معامله: 45.0 ثانیه", rendered)
        self.assertIn("STOP_LOSS=1", rendered)
        self.assertIn("TAKE_PROFIT=1", rendered)
        self.assertIn("منبع فنی خروج معاملات: ENGINE_RULE=1، LIVE_TICK_PROTECTION=1", rendered)
        self.assertIn("مدت نگهداری به تفکیک علت خروج: STOP_LOSS: 1 معامله، میانگین 18.0 ثانیه", rendered)
        self.assertIn("TAKE_PROFIT: 1 معامله، میانگین 72.0 ثانیه", rendered)

    def test_connected_selected_trades_replace_stale_startup_phase(self):
        import time
        worker = Mock()
        worker.is_alive.return_value = True
        now = time.monotonic()
        base = {
            "worker_phase": "connected_waiting_for_trade",
            "websocket_connected": True,
            "last_selected_symbol_trade_at": now,
            "selected_symbol_trade_count": 300,
        }
        cases = (
            ({"candle_count": 3, "builder_ready": False},
             "collecting_selected_symbol_candles", "WARMING_UP"),
            ({"candle_count": 5, "builder_ready": False},
             "preliminary_monitoring", "WARMING_UP"),
            ({"candle_count": 23, "builder_ready": True},
             "analysis_ready_waiting_for_scan", "WAITING_FOR_FIRST_SCAN"),
        )
        for telemetry, expected_phase, expected_health in cases:
            with self.subTest(expected_phase=expected_phase):
                app = SimpleNamespace(
                    auto_trader_thread=worker,
                    auto_health=dict(base, **telemetry),
                )
                health = build_ai_diagnostic_context(app)["engine"]["health"]
                self.assertEqual(health["worker_phase"], expected_phase)
                self.assertEqual(health["health_state"], expected_health)

    def test_warmup_report_explains_remaining_candles_and_deferred_scan(self):
        import time
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={
                "worker_phase": "collecting_selected_symbol_candles",
                "websocket_connected": True,
                "last_selected_symbol_trade_at": time.monotonic(),
                "candle_count": 1,
                "analysis_required_candles": 23,
                "candle_interval_seconds": 60,
                "builder_ready": False,
                "last_scan_at": None,
            },
        )
        rendered = "\n".join(build_engine_health_report_lines(app))
        self.assertIn("کندل‌های باقی‌مانده تا تحلیل: 22", rendered)
        self.assertIn("بازه هر کندل (ثانیه): 60", rendered)
        self.assertIn("هنوز اجرا نشده؛ در انتظار تکمیل کندل‌های معتبر", rendered)

    def test_stopped_engine_does_not_present_old_candle_count_as_live_remaining(self):
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = False
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={
                "worker_phase": "blocked_by_persisted_state",
                "candle_count": 6,
                "analysis_required_candles": 23,
                "builder_ready": False,
            },
        )
        rendered = "\n".join(build_engine_health_report_lines(app))
        self.assertIn(
            "کندل‌های باقی‌مانده تا تحلیل: در دسترس نیست؛ موتور اصلی زنده نیست "
            "(آخرین شمارش ثبت‌شده: 6 کندل بسته).",
            rendered,
        )
        self.assertNotIn("کندل‌های باقی‌مانده تا تحلیل: 17", rendered)

    def test_engine_report_uses_contiguous_one_minute_builder_progress(self):
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            auto_trader_thread=worker,
            auto_health={
                "websocket_connected": True,
                "candle_count": 6,
                "analysis_required_candles": 23,
                "builder_ready": False,
                "per_symbol_health": {
                    "BTC_USDT": {
                        "multi_timeframe_ready": False,
                        "multi_timeframe_agreement": False,
                        "timeframe_closed_candles": {
                            "1": 0, "5": 0, "15": 0,
                        },
                        "builder": {
                            "closed_candles": 6,
                            "contiguous_closed_candles": 6,
                        },
                    }
                },
            },
        )
        rendered = "\n".join(build_engine_health_report_lines(app))
        self.assertIn("پیشرفت کندل‌های یک‌دقیقه‌ای نماد انتخابی: 1m: 6/23 (contiguous closed candles)", rendered)
        self.assertIn("۲۳ کندل بسته و پیوستهٔ ۱m", rendered)
        self.assertIn("۵m/۱۵m شرط ورود نیستند", rendered)
        self.assertNotIn("5m=0/3", rendered)
        self.assertNotIn("15m=0/2", rendered)

    def test_selected_symbol_readiness_uses_contiguous_count_and_reports_reconnect_blockers(self):
        import time
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            auto_trader_thread=worker,
            auto_health={
                "websocket_connected": True,
                "last_selected_symbol_trade_at": time.monotonic(),
                "candle_count": 37,
                "analysis_required_candles": 23,
                "builder_ready": True,
                "per_symbol_health": {
                    "BTC_USDT": {
                        "market_history_ready": False,
                        "timeframe_closed_candles": {"1": 37, "5": 0, "15": 0},
                        "builder": {
                            "closed_candles": 37,
                            "contiguous_closed_candles": 30,
                            "usable_closed_candles": 30,
                            "ready": False,
                            "has_forming_candle": True,
                            "forming_adjacent": False,
                            "ready_blockers": [
                                "forming_candle_not_adjacent",
                                "reconnect_warmup_pending",
                            ],
                        },
                    }
                },
            },
        )
        rendered = "\n".join(build_engine_health_report_lines(app))
        self.assertIn("پیشرفت کندل‌های یک‌دقیقه‌ای نماد انتخابی: 1m: 23/23", rendered)
        self.assertIn("کندل‌های باقی‌مانده تا تحلیل: 0", rendered)
        self.assertIn(
            "آمادگی واقعی کندل‌ساز نماد انتخابی: ready=False, "
            "blockers=forming_candle_not_adjacent,reconnect_warmup_pending",
            rendered,
        )
        self.assertIn("آماده‌بودن کندل‌ساز: False", rendered)
        self.assertIn("سلامت جریان معاملات: WARMING_UP", rendered)

    def test_dead_worker_is_reported_even_if_socket_flag_is_true(self):
        worker = Mock()
        worker.is_alive.return_value = False
        app = SimpleNamespace(auto_trader_thread=worker,
                              auto_health={"websocket_connected": True})
        self.assertEqual(
            build_ai_diagnostic_context(app)["engine"]["health"]["health_state"],
            "WORKER_STOPPED",
        )

    def test_ready_builder_report_explains_waiting_for_first_scan(self):
        import time
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={
                "worker_phase": "analysis_ready_waiting_for_scan",
                "websocket_connected": True,
                "last_selected_symbol_trade_at": time.monotonic(),
                "candle_count": 23,
                "analysis_required_candles": 23,
                "candle_interval_seconds": 60,
                "builder_ready": True,
                "last_scan_at": None,
            },
        )
        rendered = "\n".join(build_engine_health_report_lines(app))
        self.assertIn(
            "کندل‌ساز آماده است؛ در انتظار نخستین تصویر تحلیلی و اسکن",
            rendered,
        )

    def test_orderbook_report_does_not_call_old_snapshot_fresh_after_poll_error(self):
        from ai_diagnostics import build_orderbook_health_report_lines
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            last_market_snapshot={
                "symbol": "BTC_USDT",
                "bids": [(100.0, 2.0)],
                "asks": [(101.0, 3.0)],
            },
            last_diagnostic_results={"depth_status": 200},
            orderbook_last_success_at="2026-11-29T10:00:00",
            orderbook_last_error="Timeout: read timed out",
            orderbook_update_count=4,
        )
        report = "\\n".join(build_orderbook_health_report_lines(app))
        self.assertIn("وضعیت آخرین دریافت دفتر سفارش: POLL_FAILED_STALE", report)
        self.assertIn("خرید=1 | فروش=1", report)
        self.assertIn("Timeout: read timed out", report)

    def test_orderbook_report_distinguishes_success_from_initial_check(self):
        from ai_diagnostics import build_orderbook_health_report_lines
        initial = SimpleNamespace(
            current_symbol="BTC_USDT",
            last_diagnostic_results={"bids": [[100, 1]], "asks": [[101, 1]]},
        )
        self.assertIn(
            "INITIAL_CHECK_SUCCESS_ONLY",
            "\\n".join(build_orderbook_health_report_lines(initial)),
        )
        live = SimpleNamespace(
            current_symbol="BTC_USDT",
            last_market_snapshot={
                "symbol": "BTC_USDT",
                "bids": [(100.0, 1.0)],
                "asks": [(101.0, 1.0)],
            },
            orderbook_last_success_at="2026-11-29T10:00:00",
            orderbook_update_count=2,
        )
        self.assertIn(
            "LATEST_POLL_SUCCESS",
            "\\n".join(build_orderbook_health_report_lines(live)),
        )

    def test_orderbook_report_marks_unverified_without_snapshot(self):
        from ai_diagnostics import build_orderbook_health_report_lines
        app = SimpleNamespace(current_symbol="BTC_USDT")
        report = "\\n".join(build_orderbook_health_report_lines(app))
        self.assertIn("وضعیت آخرین دریافت دفتر سفارش: NOT_VERIFIED", report)

    def test_first_poll_failure_marks_initial_connection_snapshot_stale(self):
        from ai_diagnostics import build_orderbook_health_report_lines
        app = SimpleNamespace(
            current_symbol="BTC_USDT",
            last_diagnostic_results={"bids": [[100, 1]], "asks": [[101, 1]],
                                     "depth_status": 200},
            orderbook_last_error="Timeout: first automatic poll failed",
            orderbook_update_count=0,
        )
        report = "\\n".join(build_orderbook_health_report_lines(app))
        self.assertIn("وضعیت آخرین دریافت دفتر سفارش: POLL_FAILED_STALE", report)
        self.assertIn("خرید=1 | فروش=1", report)
        self.assertIn("Timeout: first automatic poll failed", report)


    def test_engine_report_separates_contiguous_and_retained_candles(self):
        from ai_diagnostics import build_engine_health_report_lines
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            current_symbol="BTC_USDT",
            auto_health={
                "worker_phase": "collecting_selected_symbol_candles",
                "websocket_connected": True,
                "candle_count": 0,
                "retained_closed_candle_count": 1,
                "builder_ready": False,
                "per_symbol_health": {
                    "BTC_USDT": {
                        "builder": {
                            "closed_candles": 1,
                            "contiguous_closed_candles": 0,
                            "usable_closed_candles": 0,
                            "fresh_contiguous_required": True,
                            "has_forming_candle": True,
                            "forming_adjacent": False,
                            "ready": False,
                            "ready_blockers": [
                                "insufficient_contiguous_closed_candles",
                                "forming_candle_not_adjacent",
                            ],
                        },
                    },
                },
            },
        )
        report = "\\n".join(build_engine_health_report_lines(app))
        self.assertIn("کندل‌های پیوسته برای تحلیل: 0", report)
        self.assertIn("کندل‌های بستهٔ نگهداری‌شده در حافظه: 1", report)
        self.assertIn("کندل‌های معتبر برای تحلیل پس از شکاف فقط داده: 0/۲۳", report)

    def test_worker_status_line_reports_verified_active_stream(self):
        import time
        worker = Mock()
        worker.is_alive.return_value = True
        now = time.monotonic()
        app = SimpleNamespace(
            auto_trader_thread=worker,
            current_symbol="BTC_USDT",
            auto_health={
                "worker_phase": "analysis_ready_waiting_for_scan",
                "websocket_connected": True,
                "last_selected_symbol_trade_at": now,
                "last_scan_at": now,
                "builder_ready": True,
                "candle_count": 23,
            },
        )
        line = build_worker_status_line(app)
        self.assertIn("ALIVE", line)
        self.assertIn("سلامت جریان: فعال", line)
        self.assertIn("WebSocket: متصل", line)

    def test_worker_status_line_distinguishes_live_thread_from_disconnected_stream(self):
        worker = Mock()
        worker.is_alive.return_value = True
        app = SimpleNamespace(
            auto_trader_thread=worker,
            auto_health={"worker_phase": "reconnecting", "websocket_connected": False},
        )
        line = build_worker_status_line(app)
        self.assertIn("ALIVE", line)
        self.assertIn("سلامت جریان: در حال اتصال یا اتصال قطع", line)
        self.assertIn("WebSocket: قطع/درحال اتصال", line)

    def test_worker_status_line_reports_stopped_thread(self):
        worker = Mock()
        worker.is_alive.return_value = False
        app = SimpleNamespace(auto_trader_thread=worker)
        self.assertEqual(build_worker_status_line(app), "STOPPED")


if __name__ == "__main__":
    unittest.main()
