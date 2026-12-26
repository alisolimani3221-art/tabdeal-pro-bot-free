import json
import os
import pathlib
import time
import tempfile
import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace

from p4a_hook import before_apk_build
from ai_diagnostics import _background_market_service_health


ROOT = pathlib.Path(__file__).resolve().parents[1]
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"
SERVICE_NAME = "org.tabdeal.futuresanalyzer.MarketKeepService"
RENDER_MARKER = """    render(
        'AndroidManifest.tmpl.xml',
        manifest_path,
        **render_args)
"""


class AndroidBackgroundKeepaliveTests(unittest.TestCase):
    def test_diagnostics_expose_standby_service_handoff_and_heartbeat(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            status_path = pathlib.Path(temp_dir) / "market-service-status.json"
            heartbeat_path = pathlib.Path(temp_dir) / "market-app-heartbeat"
            status_path.write_text(json.dumps({
                "state": "collecting_market_data",
                "detail": "",
                "worker_phase": "connected",
                "websocket_connected": True,
                "received_messages": 42,
                "valid_market_trades": 39,
                "closed_candles": 8,
                "durable_candle_count": 8,
                "last_error": "",
                "updated_at_ms": int(time.time() * 1000),
            }), encoding="utf-8")
            heartbeat_path.write_text(str(time.time()), encoding="ascii")

            health = _background_market_service_health(
                SimpleNamespace(user_data_dir=temp_dir)
            )

            self.assertEqual(health["state"], "collecting_market_data")
            self.assertEqual(health["detail"], "")
            self.assertTrue(health["websocket_connected"])
            self.assertEqual(health["worker_phase"], "connected")
            self.assertEqual(health["received_messages"], 42)
            self.assertEqual(health["valid_market_trades"], 39)
            self.assertEqual(health["closed_candles"], 8)
            self.assertEqual(health["durable_candle_count"], 8)
            self.assertIsNotNone(health["heartbeat_age_seconds"])
            self.assertLess(health["heartbeat_age_seconds"], 2.0)
            self.assertIsNotNone(health["status_age_seconds"])
            self.assertLess(health["status_age_seconds"], 2.0)

    def test_standby_service_reports_real_socket_and_trade_health(self):
        source = (ROOT / "services/marketdata.py").read_text(encoding="utf-8")
        self.assertIn("on_health=on_health", source)
        self.assertIn('"collector_connecting"', source)
        self.assertIn('"server_unavailable"', source)
        self.assertIn('"server_connected_waiting_for_history"', source)
        self.assertIn('"server_candle_feed_ready"', source)
        self.assertIn('"last_trade_time_ms"', source)
        self.assertIn('"contiguous_closed_candles"', source)
        self.assertIn('"upstream_connected"', source)

    def test_diagnostics_fail_safely_when_standby_status_is_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            health = _background_market_service_health(
                SimpleNamespace(user_data_dir=temp_dir)
            )
            self.assertEqual(health["state"], "not_recorded")
            self.assertIsNone(health["heartbeat_age_seconds"])
            self.assertIsNone(health["status_age_seconds"])

    def test_native_service_is_declared_in_same_app_process(self):
        spec = (ROOT / "buildozer.spec").read_text(encoding="utf-8")
        java = (ROOT / "android_src/org/tabdeal/futuresanalyzer/MarketKeepService.java").read_text(encoding="utf-8")
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        hook = (ROOT / "p4a_hook.py").read_text(encoding="utf-8")

        self.assertIn("android.add_src = android_src", spec)
        self.assertIn("p4a.branch = develop", spec)
        self.assertIn("p4a.commit = 32994bea648eddf6808477ac91cd74632287a7fe", spec)
        self.assertIn("p4a.extra_args = --extra-manifest-application-xml", spec)
        self.assertNotIn("p4a.branch = v2024.01.21", spec)
        self.assertNotIn("p4a.hook = p4a_hook.py", spec)
        self.assertIn("foregroundServiceType", spec)
        self.assertIn("PROPERTY_SPECIAL_USE_FGS_SUBTYPE", spec)
        self.assertIn("START_NOT_STICKY", java)
        self.assertIn("FOREGROUND_SERVICE_TYPE_SPECIAL_USE", java)
        self.assertIn("PARTIAL_WAKE_LOCK", java)
        self.assertIn("wakeLock.release()", java)
        self.assertIn('autoclass("org.tabdeal.futuresanalyzer.ServiceMarketdata")', source)
        self.assertIn("run_worker_with_market_stream_lease", source)
        self.assertIn('"market-stream.lock"', source)
        self.assertIn('"market-app-heartbeat"', source)

    def test_manifest_hook_patches_build_script_and_injects_after_render(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            dist_dir = pathlib.Path(temp_dir)
            build_script = dist_dir / "build.py"
            build_script.write_text(
                "def _build():\n" + RENDER_MARKER + "\n",
                encoding="utf-8",
            )
            toolchain = SimpleNamespace(_dist=SimpleNamespace(dist_dir=temp_dir))

            before_apk_build(toolchain)
            patched_once = build_script.read_text(encoding="utf-8")
            self.assertIn(
                "Futures Analyzer: add its same-process foreground keepalive service.",
                patched_once,
            )
            self.assertLess(
                patched_once.index("manifest_path,"),
                patched_once.index("Futures Analyzer: add its same-process foreground keepalive service."),
            )

            before_apk_build(toolchain)  # Must be idempotent on retries.
            self.assertEqual(build_script.read_text(encoding="utf-8"), patched_once)

            manifest_path = dist_dir / "src" / "main" / "AndroidManifest.xml"

            def fake_render(_template, output_path, **_kwargs):
                output_path = pathlib.Path(output_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
                    '<application android:label="Futures Analyzer">'
                    '<activity android:name="org.kivy.android.PythonActivity" />'
                    '</application></manifest>',
                    encoding="utf-8",
                )

            namespace = {
                "render": fake_render,
                "manifest_path": str(manifest_path),
                "render_args": {},
            }
            exec(compile(patched_once, str(build_script), "exec"), namespace)
            namespace["_build"]()

            root = ET.parse(manifest_path).getroot()
            app = root.find("application")
            services = [
                item for item in app.findall("service")
                if item.get(ANDROID_NS + "name") == SERVICE_NAME
            ]
            self.assertEqual(len(services), 1)
            service = services[0]
            self.assertEqual(service.get(ANDROID_NS + "exported"), "false")
            self.assertEqual(
                service.get(ANDROID_NS + "foregroundServiceType"),
                "specialUse",
            )
            prop = service.find("property")
            self.assertIsNotNone(prop)
            self.assertEqual(
                prop.get(ANDROID_NS + "name"),
                "android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE",
            )

    def test_kivy_pause_preserves_workers_and_resume_restores_saved_mode(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        pause_start = source.index("    def on_pause(self):")
        resume_start = source.index("    def on_resume(self):", pause_start)
        start_start = source.index("    def on_start(self):", resume_start)
        pause = source[pause_start:resume_start]
        resume = source[resume_start:start_start]
        resume_helper_start = source.index("    def _resume_paper_monitor_if_requested")
        resume_helper_end = source.index("    def _schedule_startup_connection_check", resume_helper_start)
        resume_helper = source[resume_helper_start:resume_helper_end]

        self.assertIn("_start_background_market_service()", pause)
        self.assertNotIn("_stop_auto_worker(", pause)
        self.assertNotIn("_stop_background_market_service()", resume)
        self.assertIn("_resume_paper_monitor_if_requested()", resume)
        self.assertIn("_schedule_startup_connection_check(0.5)", resume)
        self.assertNotIn("start_read_only_market_data()", resume)
        self.assertNotIn("start_auto_paper_trader(", resume)
        self.assertIn('mode == "paper"', resume_helper)
        self.assertIn("start_auto_paper_trader(entries_paused=False)", resume_helper)
        self.assertIn("start_read_only_market_data()", resume_helper)
        self.assertIn("_start_background_market_service()", source[source.index("    def start_auto_paper_trader"):pause_start])

    def test_closing_ui_keeps_active_market_worker_and_foreground_service(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        stop_start = source.index("    def on_stop(self):")
        stop_end = source.find('\n\nif __name__ == "__main__":', stop_start)
        if stop_end < 0:
            stop_end = len(source)
        stop = source[stop_start:stop_end]
        preserve = stop[:stop.index("        self._stop_background_market_service()")]

        self.assertIn("keep_monitoring", stop)
        self.assertIn("self._start_background_market_service()", preserve)
        self.assertIn("return", preserve)
        self.assertNotIn("self._stop_auto_worker(", preserve)
        self.assertIn("self._persist_paper_engine_state(engine)", preserve)

        start_start = source.index("    def _on_start_unprotected(self):")
        start_end = source.index("\n    def ", start_start + 10)
        start = source[start_start:start_end]
        wrapper_start = source.index("    def on_start(self):")
        wrapper_end = source.index("\n    def ", wrapper_start + 10)
        wrapper = source[wrapper_start:wrapper_end]
        self.assertIn("self._on_start_unprotected()", wrapper)
        self.assertIn("startup-crash.log", wrapper)
        self.assertIn("existing_worker.is_alive()", start)
        self.assertIn('data_worker = getattr(self, "read_only_market_data_thread", None)', start)
        self.assertIn("data_worker.is_alive()", start)
        self.assertIn("self._stop_background_market_service()", start)

    def test_startup_restores_saved_mode_and_keeps_live_trading_disabled(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        start = source[source.index("    def _on_start_unprotected(self):"):]
        helper_start = source.index("    def _resume_paper_monitor_if_requested")
        helper_end = source.index("    def _schedule_startup_connection_check", helper_start)
        resume = source[helper_start:helper_end]

        # Startup must restore the saved mode instead of silently requiring
        # the user to tap both monitoring and the paper engine after each launch.
        self.assertIn("self._resume_paper_monitor_if_requested()", start)
        self.assertIn('mode = intent.get("mode") if intent else "paper"', resume)
        self.assertIn('if intent and intent.get("mode") == "stopped"', resume)
        self.assertIn('if mode == "read_only":', resume)
        self.assertIn('if mode == "paper_monitor":', resume)
        self.assertIn('if mode == "paper":', resume)
        self.assertIn("self.start_read_only_market_data()", resume)
        self.assertIn("self.start_auto_paper_trader(entries_paused=False)", resume)
        self.assertIn("self._schedule_startup_connection_check(1.5)", start)

        # The restore path may start paper simulation only; it must not submit
        # exchange orders or alter account/leverage state.
        for forbidden in ("create_order(", "place_order(", "cancel_order(", "set_leverage("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, resume)


    def test_separate_sticky_market_service_has_one_stream_owner(self):
        spec = (ROOT / "buildozer.spec").read_text(encoding="utf-8")
        service = (ROOT / "services/marketdata.py").read_text(encoding="utf-8")
        lease = (ROOT / "market_stream_lease.py").read_text(encoding="utf-8")
        source = (ROOT / "main.py").read_text(encoding="utf-8")

        self.assertIn(
            "services = Marketdata:services/marketdata.py:foreground:sticky:foregroundServiceType=specialUse",
            spec,
        )
        self.assertIn("FOREGROUND_SERVICE_SPECIAL_USE", spec)
        self.assertIn("ServiceMarketdata", source)
        self.assertIn("run_worker_with_market_stream_lease", source)
        self.assertIn("MarketStreamLease", service)
        self.assertIn("from server_candle_feed import ServerCandleFeed", service)
        self.assertNotIn("from candle_archive import", service)
        self.assertNotIn("ReadOnlyMarketDataWorker", service)
        self.assertIn("HEARTBEAT_STALE_SECONDS", service)
        self.assertIn('worker.stop(reason="app_process_returned")', service)
        self.assertIn("fcntl.flock", lease)
        self.assertIn("LOCK_EX", lease)

    def test_market_service_config_is_private_and_manual_stop_is_explicit(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("market-service-config.json", source)
        self.assertIn("market-service-stop", source)
        self.assertIn("market-app-heartbeat", source)
        self.assertIn("market-service-start-status.json", source)
        self.assertIn('"start_api_accepted"', source)
        self.assertIn('"start_failed"', source)
        self.assertIn("service_class.start(activity, self.user_data_dir)", source)
        self.assertIn("service_class.stop(activity)", source)
        self.assertIn("keep_activity.startForegroundService(keep_intent)", source)
        self.assertIn("keep_activity.startService(keep_intent)", source)
        self.assertIn("keep_activity.stopService(keep_intent)", source)
        start = source.index("    def _start_background_market_service")
        end = source.index("    def on_pause", start)
        starter = source[start:end]
        self.assertLess(
            starter.index("startForegroundService(keep_intent)"),
            starter.index("service_class.start(activity, self.user_data_dir)"),
        )


    def test_pyjnius_reads_android_sdk_version_from_nested_version_class(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('autoclass("android.os.Build$VERSION")'), 2)
        self.assertEqual(source.count("build_version.SDK_INT"), 2)
        self.assertIn("if int(build_version.SDK_INT) >= 26:", source)
        self.assertIn("if int(build_version.SDK_INT) >= 33:", source)
        self.assertNotIn("build.VERSION.SDK_INT", source)
        self.assertNotIn('autoclass("android.os.Build")', source)

    def test_diagnostics_expose_app_side_service_start_result(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            status_path = pathlib.Path(temp_dir) / "market-service-start-status.json"
            status_path.write_text(json.dumps({
                "state": "start_failed",
                "detail": "RuntimeError: foreground service denied",
                "updated_at_ms": int(time.time() * 1000),
            }), encoding="utf-8")
            health = _background_market_service_health(
                SimpleNamespace(user_data_dir=temp_dir)
            )
            self.assertEqual(health["app_start_state"], "start_failed")
            self.assertIn("foreground service denied", health["app_start_detail"])

    def test_shared_stream_owner_keeps_app_heartbeat_alive(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        start = source.index("    def _start_market_service_heartbeat")
        end = source.index("    def _stop_market_service_heartbeat", start)
        heartbeat = source[start:end]
        self.assertIn("read_only_shared_stream_mode", heartbeat)
        self.assertIn("auto_trader_thread", heartbeat)
        self.assertIn("read_only_market_data_thread", heartbeat)
        self.assertIn("any(owner is not None and owner.is_alive()", heartbeat)

    def test_background_diagnostics_without_storage_path_are_complete(self):
        health = _background_market_service_health(SimpleNamespace())
        self.assertEqual(health["state"], "not_available")
        self.assertEqual(health["app_start_state"], "not_available")
        self.assertIsNone(health["heartbeat_age_seconds"])

    def test_required_android_permissions_are_declared(self):
        spec = (ROOT / "buildozer.spec").read_text(encoding="utf-8")
        for permission in (
            "INTERNET", "FOREGROUND_SERVICE",
            "FOREGROUND_SERVICE_SPECIAL_USE", "POST_NOTIFICATIONS", "WAKE_LOCK",
        ):
            with self.subTest(permission=permission):
                self.assertIn(permission, spec)

    def test_read_only_health_callback_reports_server_only_source(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        start = source.index("        def report_health(snapshot):")
        end = source.index("\n        worker = ServerCandleFeed", start)
        callback = source[start:end]

        # The callback must describe the Worker as the sole source and must
        # not imply that a local archive or phone WebSocket is being used.
        self.assertIn('ServerCandleFeed(', source)
        self.assertIn("منبع کندل: فقط سرور Cloudflare", callback)
        self.assertIn('snapshot.get("last_price")', callback)
        self.assertIn("کش محلی و WebSocket گوشی استفاده نمی‌شود", callback)


    def test_paper_consumer_does_not_stop_independent_server_candle_feed(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        start = source.index("    def _paper_stream_worker(self, symbol, builder, engine):")
        end = source.index("\n    def update_live_price_chart", start)
        consumer = source[start:end]
        self.assertIn("return self._server_only_paper_stream_worker(symbol, builder, engine)", consumer)
        server_start = source.index("    def _server_only_paper_stream_worker(self, symbol, builder, engine):")
        server_end = source.index("\n    def _paper_stream_worker", server_start)
        runner = source[server_start:server_end]
        self.assertNotIn("worker.stop(", runner)
        self.assertIn('worker_phase="halted_by_safety"', runner)

    def test_server_warmup_does_not_scan_until_a_new_closed_candle(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        start = source.index("    def _server_only_paper_stream_worker(self, symbol, builder, engine):")
        end = source.index("\n    def _paper_stream_worker", start)
        runner = source[start:end]
        self.assertIn("last_scanned_closed_open = None", runner)
        self.assertIn("should_scan = last_scanned_closed_open != last_closed_open", runner)
        self.assertIn("if should_scan and not self.auto_stop_event.is_set()", runner)
        self.assertIn("engine.process_scan([technical])", runner)

    def test_server_warmup_health_reports_actual_builder_readiness(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        start = source.index("    def _server_only_paper_stream_worker(self, symbol, builder, engine):")
        end = source.index("\n    def _paper_stream_worker", start)
        runner = source[start:end]
        self.assertIn('builder_status.get("ready") is not True', runner)
        self.assertIn('builder_ready=bool(builder_status.get("ready"))', runner)
        self.assertIn('worker_phase="waiting_for_server_candles"', runner)
        self.assertIn('worker_phase="server_only_scanning"', runner)



if __name__ == "__main__":
    unittest.main()
