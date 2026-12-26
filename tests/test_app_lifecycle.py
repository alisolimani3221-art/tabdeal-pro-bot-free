import ast
import json
import os
import re
from pathlib import Path
import tempfile
import threading
import traceback
import unittest
from unittest.mock import Mock, patch

from app_runtime_guard import AppRuntimeGuard
from paper_runner_gate import ensure_paper_runner_ready
from paper_trader import PaperTradingEngine
from trade_coordinator_session import TradeCoordinatorSession
from market_data_worker import _safe_close_websocket
from market_monitor_intent import (
    save_market_monitor_intent, load_market_monitor_intent,
    clear_market_monitor_intent,
)


# Load the actual lifecycle method bodies from main.py without importing Kivy.
# The CI validation image intentionally does not install the Android UI runtime.
MAIN_SOURCE = Path(__file__).resolve().parents[1] / "main.py"
MAIN_TREE = ast.parse(MAIN_SOURCE.read_text(encoding="utf-8"))
APP_CLASS = next(
    node for node in MAIN_TREE.body
    if isinstance(node, ast.ClassDef) and node.name == "FuturesAnalyzerApp"
)
METHOD_NAMES = {
    "on_start", "_on_start_unprotected", "on_stop", "_paper_stream_worker_guarded", "_stop_auto_worker", "stop_auto_paper_trader", "start_auto_paper_trader", "_update_engine_health", "_schedule_rearmed_paper_runner", "request_rearm_paper_runner",
    "_persist_paper_engine_state", "start_read_only_market_data", "stop_read_only_market_data",
    "_resume_paper_monitor_if_requested", "_schedule_startup_connection_check",
    "on_resume",
}
METHOD_NODES = [
    node for node in APP_CLASS.body
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    and node.name in METHOD_NAMES
]
LIFECYCLE_GLOBALS = {
    "os": os,
    "re": re,
    "json": json,
    "threading": threading,
    "traceback": traceback,
    "AppRuntimeGuard": AppRuntimeGuard,
    "TradeCoordinatorSession": TradeCoordinatorSession,
    "ensure_paper_runner_ready": ensure_paper_runner_ready,
    "Clock": Mock(),
    "save_market_monitor_intent": save_market_monitor_intent,
    "load_market_monitor_intent": load_market_monitor_intent,
    "clear_market_monitor_intent": clear_market_monitor_intent,
    "_safe_close_websocket": _safe_close_websocket,
}
exec(
    compile(ast.Module(body=METHOD_NODES, type_ignores=[]), str(MAIN_SOURCE), "exec"),
    LIFECYCLE_GLOBALS,
)


class LifecycleHarness:
    """Exercise the real lifecycle method bodies without creating a Kivy window."""

    on_start = LIFECYCLE_GLOBALS["on_start"]
    _on_start_unprotected = LIFECYCLE_GLOBALS["_on_start_unprotected"]
    _paper_stream_worker_guarded = LIFECYCLE_GLOBALS["_paper_stream_worker_guarded"]
    on_stop = LIFECYCLE_GLOBALS["on_stop"]
    _stop_auto_worker = LIFECYCLE_GLOBALS["_stop_auto_worker"]
    stop_auto_paper_trader = LIFECYCLE_GLOBALS["stop_auto_paper_trader"]
    start_auto_paper_trader = LIFECYCLE_GLOBALS["start_auto_paper_trader"]
    _update_engine_health = LIFECYCLE_GLOBALS["_update_engine_health"]
    _schedule_rearmed_paper_runner = LIFECYCLE_GLOBALS["_schedule_rearmed_paper_runner"]
    request_rearm_paper_runner = LIFECYCLE_GLOBALS["request_rearm_paper_runner"]
    _persist_paper_engine_state = LIFECYCLE_GLOBALS["_persist_paper_engine_state"]
    start_read_only_market_data = LIFECYCLE_GLOBALS["start_read_only_market_data"]
    stop_read_only_market_data = LIFECYCLE_GLOBALS["stop_read_only_market_data"]
    _resume_paper_monitor_if_requested = LIFECYCLE_GLOBALS["_resume_paper_monitor_if_requested"]
    _schedule_startup_connection_check = LIFECYCLE_GLOBALS["_schedule_startup_connection_check"]
    on_resume = LIFECYCLE_GLOBALS["on_resume"]

    def _stop_background_market_service(self):
        # Native Android service calls are intentionally stubbed in this
        # platform-neutral lifecycle harness.
        return True

    def _start_background_market_service(self):
        return True

    def __init__(self, user_data_dir):
        self.user_data_dir = user_data_dir
        self.auto_stop_event = threading.Event()
        self.auto_trader_thread = None
        self.auto_ws = None
        self.auto_engine = None
        self._paper_state_lock = threading.RLock()
        self.update_auto_status = Mock()
        self.start_read_only_market_data = Mock()


class FakeButton:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.handlers = {}

    def bind(self, **kwargs):
        self.handlers.update(kwargs)

    def press(self):
        self.handlers["on_press"](self)


class FakePopup:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.dismissed = False
        self.opened = False

    def dismiss(self):
        self.dismissed = True

    def open(self):
        self.opened = True


class AppLifecycleIntegrationTests(unittest.TestCase):
    def test_startup_warmup_uses_contiguous_not_archived_candle_count(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn('startup_builder_status.get("contiguous_closed_candles", 0)', source)
        self.assertIn(').format(contiguous_count)', source)
        self.assertNotIn('retained_count = min(builder.status()["closed_candles"], 23)', source)

    def test_internal_stream_migration_forces_paused_recovery_from_normal_paper_mode(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        start = source.index("    def start_auto_paper_trader(")
        end = source.index("\n    def _stop_auto_worker", start)
        method = source[start:end]
        self.assertIn("internal_stream_recovered = (", method)
        self.assertIn("engine.reclassify_internal_shared_stream_exit_as_data_gap()", method)
        self.assertIn("if internal_stream_recovered:", method)
        self.assertIn("entries_paused = True", method)
        self.assertNotIn("entries_paused and", method)
        # Reclassification preserves the halt; no emergency-stop clearing is allowed.
        self.assertIn("23-fresh-candle and daily-risk gates remain authoritative", method)

    def test_internal_stream_migration_forces_paused_recovery_from_normal_paper_mode(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        start = source.index("    def start_auto_paper_trader(")
        end = source.index("\n    def _stop_auto_worker", start)
        method = source[start:end]
        self.assertIn("internal_stream_recovered = (", method)
        self.assertIn("engine.reclassify_internal_shared_stream_exit_as_data_gap()", method)
        self.assertIn("if internal_stream_recovered:", method)
        self.assertIn("entries_paused = True", method)
        self.assertNotIn("entries_paused and", method)
        self.assertIn("23-fresh-candle and daily-risk gates remain authoritative", method)

    def test_paper_engine_safety_halt_preserves_read_only_market_collector(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        worker_start = source.index("    def _paper_stream_worker(self, symbol, builder, engine):")
        worker_end = source.index("\n    def update_live_price_chart", worker_start)
        worker = source[worker_start:worker_end]
        failure_start = worker.index("except Exception as scan_exc:")
        failure_end = worker.index("if preserved_reason == \"MAX_LOSS\":", failure_start)
        failure = worker[failure_start:failure_end]
        self.assertIn('mode="paper_monitor"', failure)
        self.assertNotIn("_safe_close_websocket(app)", failure)
        cleanup_start = worker.index("finally:", worker.index("shared_event_queue"))
        cleanup_end = worker.index("self.auto_ws = None", cleanup_start)
        cleanup = worker[cleanup_start:cleanup_end]
        self.assertIn('intent.get("mode") != "paper_monitor"', cleanup)
        self.assertIn('shared_market_worker.stop(reason="paper_engine_stopped")', cleanup)

    def test_terminal_paper_halts_keep_shared_readonly_collector_alive(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        worker_start = source.index("    def _paper_stream_worker(self, symbol, builder, engine):")
        worker_end = source.index("\n    def update_live_price_chart", worker_start)
        worker = source[worker_start:worker_end]
        scan_start = worker.index("def periodic_paper_scan():")
        scan_end = worker.index("# Attach the paper engine to the already-running read-only worker.", scan_start)
        scan = worker[scan_start:scan_end]
        # The scan consumer may stop on a safety lock, but must never close
        # app/shared_market_worker: that object owns the independent monitor socket.
        self.assertNotIn("_safe_close_websocket(app)", scan)
        self.assertGreaterEqual(scan.count('mode="paper_monitor"'), 2)
        self.assertIn("self.auto_stop_event.set()", scan)

    def test_shared_queue_overflow_halts_consumer_without_stopping_monitor(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn('worker_phase="halted_shared_queue_overflow"', source)
        overflow_start = source.index('worker_phase="halted_shared_queue_overflow"')
        overflow_end = source.index("shared_market_event_queue_full", overflow_start)
        overflow = source[overflow_start:overflow_end]
        self.assertNotIn('shared_market_worker.stop(reason="paper_shared_queue_overflow")', overflow)
        self.assertIn('mode="paper_monitor"', source[max(0, overflow_start-2200):overflow_start+300])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp.cleanup()


    def test_pre_kivy_bootstrap_installs_python_and_native_crash_capture(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        install_at = source.index("_install_early_crash_diagnostics()")
        requests_import_at = source.index("import requests")
        certifi_import_at = source.index("import certifi")
        first_app_dependency = source.index("from android_tls import")
        self.assertLess(install_at, requests_import_at)
        self.assertLess(install_at, certifi_import_at)
        self.assertLess(install_at, first_app_dependency)
        bootstrap = source[source.index("def _install_early_crash_diagnostics"):first_app_dependency]
        self.assertIn("sys.excepthook = _write_early_error", bootstrap)
        self.assertIn("threading.excepthook = _write_thread_error", bootstrap)
        self.assertIn("faulthandler.enable(file=handle, all_threads=True)", bootstrap)
        self.assertIn("startup-crash.log", bootstrap)

    def test_start_stop_restart_recovers_persisted_emergency_halt(self):
        first = LifecycleHarness(self.temp.name)
        first.on_start()

        self.assertTrue(first.runtime_lock_ready)
        self.assertTrue(first.runtime_guard.held)
        self.assertIsNotNone(first.coordinator_session)
        first.coordinator_session.emergency_stop("lifecycle integration test")
        first.on_stop()
        self.assertFalse(first.runtime_guard.held)

        # A fresh app instance must reload the durable halt and fail closed.
        second = LifecycleHarness(self.temp.name)
        second.on_start()
        self.assertTrue(second.runtime_lock_ready)
        self.assertTrue(second.runtime_guard.held)
        # Keep the validated session available for guarded diagnostics/re-arm UI,
        # but the persisted halt must still block the paper runner.
        self.assertIsNotNone(second.coordinator_session)
        self.assertTrue(second.coordinator_session.snapshot()["halted"])
        self.assertIn("PaperRunnerGateError", second.coordinator_session_error)
        with self.assertRaisesRegex(Exception, "persistent emergency stop"):
            ensure_paper_runner_ready(second.runtime_guard, second.coordinator_session)
        second.on_stop()
        self.assertFalse(second.runtime_guard.held)

    def test_on_start_contains_unexpected_native_startup_failure_and_logs_it(self):
        app = LifecycleHarness(self.temp.name)
        app._stop_background_market_service = Mock(
            side_effect=RuntimeError("simulated native service startup failure")
        )

        # A platform/native startup exception must not escape Kivy's lifecycle
        # callback and close the main screen.
        self.assertIsNone(app.on_start())
        crash_log = Path(self.temp.name) / "startup-crash.log"
        self.assertTrue(crash_log.is_file())
        self.assertIn("simulated native service startup failure",
                      crash_log.read_text(encoding="utf-8"))
        app.update_auto_status.assert_called_once()
        self.assertIn("RuntimeError", app.startup_error)

    def test_on_start_contains_base_exception_and_logs_it(self):
        app = LifecycleHarness(self.temp.name)
        app._on_start_unprotected = Mock(
            side_effect=KeyboardInterrupt("simulated startup interruption")
        )

        self.assertIsNone(app.on_start())
        crash_log = Path(self.temp.name) / "startup-crash.log"
        self.assertTrue(crash_log.is_file())
        self.assertIn("simulated startup interruption",
                      crash_log.read_text(encoding="utf-8"))
        self.assertIn("KeyboardInterrupt", app.startup_error)

    def test_worker_normal_early_return_publishes_terminal_state(self):
        app = LifecycleHarness(self.temp.name)
        app.auto_health_lock = threading.RLock()
        app.auto_health = {}
        app._paper_stream_worker = Mock(return_value=None)
        engine = Mock()
        engine.halted = True
        engine.halt_reason = "DAILY_MAX_LOSS"
        engine.halt_detail = "daily limit reached"
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app._paper_stream_worker_guarded("BTC_USDT", Mock(), engine)

        self.assertEqual(app.auto_health["worker_phase"], "halted_by_safety")
        self.assertEqual(app.auto_health["worker_stop_reason"],
                         "DAILY_MAX_LOSS: daily limit reached")
        clock.schedule_once.assert_called_once()
        self.assertIn("DAILY_MAX_LOSS", clock.schedule_once.call_args.args[0].__defaults__[0])

    def test_unexpected_worker_exception_is_logged_and_reported(self):
        app = LifecycleHarness(self.temp.name)
        app.auto_health_lock = threading.RLock()
        app.auto_health = {}
        app._paper_stream_worker = Mock(
            side_effect=RuntimeError("simulated worker thread crash")
        )
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app._paper_stream_worker_guarded("BTC_USDT", Mock(), Mock())

        # UI updates are deliberately marshalled onto Kivy's main thread.
        # Execute the scheduled callback as the event loop would.
        clock.schedule_once.assert_called_once()
        callback, delay = clock.schedule_once.call_args.args
        self.assertEqual(delay, 0)
        callback(0)

        crash_log = Path(self.temp.name) / "worker-crash.log"
        self.assertTrue(crash_log.is_file())
        self.assertIn("simulated worker thread crash",
                      crash_log.read_text(encoding="utf-8"))
        self.assertEqual(app.auto_health["worker_phase"], "worker_crashed")
        self.assertTrue(app.auto_stop_event.is_set())
        app.update_auto_status.assert_called_once()
        self.assertIn("worker-crash.log", app.update_auto_status.call_args.args[0])

    def test_start_callback_does_not_read_worker_local_coordinator_before_ready(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        start_at = source.index("    def start_auto_paper_trader(self, entries_paused=False):")
        end_at = source.index("\n    def _stop_auto_worker", start_at)
        start_method = source[start_at:end_at]

        # The coordinator is constructed inside the background worker, after
        # start_auto_paper_trader() has already returned to the Kivy event loop.
        # Reading a bare local name here raises NameError and closes the app.
        self.assertNotRegex(start_method, r"(?<![A-Za-z0-9_])coordinator\.status\(")
        self.assertIn(
            'active_coordinator = getattr(self, "auto_multi_symbol_coordinator", None)',
            start_method,
        )
        self.assertIn("self.auto_multi_symbol_coordinator = None", start_method)



    def test_saved_monitor_intent_restores_symbol_and_selected_mode(self):
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            for mode, symbol in (("paper", "ETH_USDT"), ("paper_monitor", "SOL_USDT"), ("read_only", "BTC_USDT")):
                with self.subTest(mode=mode):
                    app = LifecycleHarness(self.temp.name)
                    app.current_symbol = "BTC_USDT"
                    app.start_auto_paper_trader = Mock()
                    app.start_read_only_market_data = Mock()
                    path = os.path.join(self.temp.name, "market-monitor-intent.json")
                    save_market_monitor_intent(path, symbol, mode=mode)
                    self.assertTrue(app._resume_paper_monitor_if_requested())
                    self.assertEqual(app.current_symbol, symbol)
                    if mode == "paper":
                        app.start_read_only_market_data.assert_called_once_with()
                        callback, delay = clock.schedule_once.call_args.args
                        self.assertEqual(delay, 0.5)
                        callback(0)
                        app.start_auto_paper_trader.assert_called_once_with(entries_paused=False)
                    elif mode == "paper_monitor":
                        app.start_auto_paper_trader.assert_called_once_with(entries_paused=True)
                        app.start_read_only_market_data.assert_not_called()
                    else:
                        app.start_read_only_market_data.assert_called_once_with()
                        app.start_auto_paper_trader.assert_not_called()
                    clock.reset_mock()
                    clear_market_monitor_intent(path)
    def test_manual_start_unpauses_entries_and_persists_paper_mode(self):
        app = LifecycleHarness(self.temp.name)
        app.current_symbol = "BTC_USDT"
        app._persist_paper_engine_state = Mock()
        live_thread = Mock()
        live_thread.is_alive.return_value = True
        app.auto_trader_thread = live_thread
        app.auto_engine = Mock()

        app.start_auto_paper_trader()

        app.auto_engine.set_entries_paused.assert_called_once_with(False)
        intent = load_market_monitor_intent(
            os.path.join(self.temp.name, "market-monitor-intent.json")
        )
        self.assertEqual(intent["mode"], "paper")
        self.assertFalse(app.read_only_shared_stream_mode)

    def test_invalid_saved_monitor_symbol_fails_closed(self):
        app = LifecycleHarness(self.temp.name)
        app.start_auto_paper_trader = Mock()
        app.start_read_only_market_data = Mock()
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        Path(path).write_text(
            '{"symbol":"BTC/USDT","mode":"paper","version":1}',
            encoding="utf-8",
        )
        self.assertFalse(app._resume_paper_monitor_if_requested())
        app.start_auto_paper_trader.assert_not_called()
        app.start_read_only_market_data.assert_not_called()


    def test_clean_install_defaults_to_automatic_paper_mode(self):
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app = LifecycleHarness(self.temp.name)
            app.start_auto_paper_trader = Mock()
            app.start_read_only_market_data = Mock()
            self.assertTrue(app._resume_paper_monitor_if_requested())
            app.start_read_only_market_data.assert_called_once_with()
            app.start_auto_paper_trader.assert_not_called()
            callback, delay = clock.schedule_once.call_args.args
            self.assertEqual(delay, 0.5)
            callback(0)
            app.start_auto_paper_trader.assert_called_once_with(entries_paused=False)
    def test_explicit_stop_is_not_overridden_on_next_start(self):
        save_market_monitor_intent(
            os.path.join(self.temp.name, "market-monitor-intent.json"),
            "BTC_USDT", mode="stopped",
        )
        app = LifecycleHarness(self.temp.name)
        app.start_auto_paper_trader = Mock()
        app.start_read_only_market_data = Mock()
        self.assertFalse(app._resume_paper_monitor_if_requested())
        app.start_auto_paper_trader.assert_not_called()
        app.start_read_only_market_data.assert_not_called()


    def test_upgrade_without_saved_intent_defaults_to_paper_with_saved_state(self):
        Path(os.path.join(self.temp.name, "paper-engine-state.json")).write_text(
            "{}", encoding="utf-8"
        )
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app = LifecycleHarness(self.temp.name)
            app.start_auto_paper_trader = Mock()
            app.start_read_only_market_data = Mock()
            self.assertTrue(app._resume_paper_monitor_if_requested())
            app.start_read_only_market_data.assert_called_once_with()
            callback, delay = clock.schedule_once.call_args.args
            self.assertEqual(delay, 0.5)
            callback(0)
            app.start_auto_paper_trader.assert_called_once_with(entries_paused=False)

    def test_on_start_schedules_paper_resume_and_connection_check(self):
        save_market_monitor_intent(
            os.path.join(self.temp.name, "market-monitor-intent.json"),
            "BTC_USDT", mode="paper",
        )
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app = LifecycleHarness(self.temp.name)
            app.start_auto_paper_trader = Mock()
            app.start_read_only_market_data = Mock()
            app.on_start()
        self.assertEqual(app.current_symbol, "BTC_USDT")
        self.assertEqual(clock.schedule_once.call_count, 2)
        callbacks = [call.args for call in clock.schedule_once.call_args_list]
        self.assertEqual([item[1] for item in callbacks], [0.5, 1.5])
        app.start_read_only_market_data.assert_called_once_with()
        app.start_auto_paper_trader.assert_not_called()
        callbacks[0][0](0)
        app.start_auto_paper_trader.assert_called_once_with(entries_paused=False)
        app.check_button = object()
        app.show_status = Mock()
        callbacks[1][0](0)
        app.show_status.assert_called_once_with(app.check_button)
        app.on_stop()

    def test_stopped_intent_is_not_restarted_on_resume_but_connection_check_remains_read_only(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="stopped")
        app = LifecycleHarness(self.temp.name)
        app._start_order_book_polling_if_verified = Mock()
        app._schedule_startup_connection_check = Mock()
        app.start_auto_paper_trader = Mock()
        app.start_read_only_market_data = Mock()
        self.assertTrue(app.on_resume())
        app._schedule_startup_connection_check.assert_called_once_with(0.5)
        app.start_auto_paper_trader.assert_not_called()
        app.start_read_only_market_data.assert_not_called()
    def test_manual_read_only_stop_persists_stopped_mode(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="read_only")
        app = LifecycleHarness(self.temp.name)
        app.current_symbol = "BTC_USDT"
        app.stop_read_only_market_data()
        self.assertEqual(load_market_monitor_intent(path)["mode"], "stopped")


    def test_on_resume_restores_read_only_and_checks_connection_without_paper(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="read_only")
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app = LifecycleHarness(self.temp.name)
            app._start_order_book_polling_if_verified = Mock()
            app._schedule_startup_connection_check = Mock()
            app.start_auto_paper_trader = Mock()
            app.start_read_only_market_data = Mock()
            self.assertTrue(app.on_resume())
        app._start_order_book_polling_if_verified.assert_called_once_with()
        app.start_read_only_market_data.assert_called_once_with()
        app.start_auto_paper_trader.assert_not_called()
        app._schedule_startup_connection_check.assert_called_once_with(0.5)

    def test_on_resume_reuses_live_paper_consumer_without_duplicate_worker(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="paper")
        live_thread = Mock()
        live_thread.is_alive.return_value = True
        app = LifecycleHarness(self.temp.name)
        app.auto_trader_thread = live_thread
        app.start_auto_paper_trader = Mock()
        app.start_read_only_market_data = Mock()
        app._start_order_book_polling_if_verified = Mock()
        app._schedule_startup_connection_check = Mock()
        app.on_resume()
        app.start_auto_paper_trader.assert_called_once_with(entries_paused=False)
        app.start_read_only_market_data.assert_not_called()
        app._schedule_startup_connection_check.assert_called_once_with(0.5)

    def test_on_resume_pauses_live_paper_consumer_for_saved_read_only_mode(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="read_only")
        paper_thread = Mock()
        paper_thread.is_alive.return_value = True
        app = LifecycleHarness(self.temp.name)
        app.auto_trader_thread = paper_thread
        app.read_only_market_data_thread = None
        app.read_only_shared_stream_mode = False
        app.auto_engine = None
        app.start_auto_paper_trader = Mock()
        app.start_read_only_market_data = Mock()
        app._start_order_book_polling_if_verified = Mock()
        app._schedule_startup_connection_check = Mock()
        app.on_resume()
        app.start_auto_paper_trader.assert_called_once_with(entries_paused=True)
        app.start_read_only_market_data.assert_not_called()
        app._schedule_startup_connection_check.assert_called_once_with(0.5)
    def test_emergency_paper_stop_persists_stopped_mode_without_rearming_monitor_or_engine(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="paper")
        app = LifecycleHarness(self.temp.name)
        app.current_symbol = "BTC_USDT"
        app.coordinator_session = Mock()
        app.coordinator_session.emergency_stop.return_value = None
        app.start_read_only_market_data = Mock()
        app.stop_auto_paper_trader()
        intent = load_market_monitor_intent(path)
        self.assertEqual(intent["mode"], "stopped")
        app.start_read_only_market_data.assert_not_called()

    def test_emergency_paper_stop_also_stops_independent_read_only_worker(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="paper")
        app = LifecycleHarness(self.temp.name)
        app.current_symbol = "BTC_USDT"
        app.coordinator_session = Mock()
        app.coordinator_session.emergency_stop.return_value = None
        app.read_only_shared_stream_mode = False
        app.read_only_market_data_worker = Mock()
        app.read_only_market_data_worker.stop.return_value = True
        app.read_only_market_data_thread = Mock()
        app.read_only_market_data_thread.is_alive.return_value = False

        app.stop_auto_paper_trader()

        app.read_only_market_data_worker.stop.assert_called_once_with(
            reason="paper_engine_stopped"
        )
        self.assertEqual(load_market_monitor_intent(path)["mode"], "stopped")


    def test_on_start_keeps_ui_safe_and_schedules_automatic_paper_start(self):
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app = LifecycleHarness(self.temp.name)
            app.start_auto_paper_trader = Mock()
            app.start_read_only_market_data = Mock()
            app.on_start()

        self.assertEqual(clock.schedule_once.call_count, 2)
        self.assertFalse(app._safe_start_mode)
        app.start_read_only_market_data.assert_called_once_with()
        app.start_auto_paper_trader.assert_not_called()
        callback, delay = clock.schedule_once.call_args_list[0].args
        self.assertEqual(delay, 0.5)
        callback(0)
        app.start_auto_paper_trader.assert_called_once_with(entries_paused=False)
        app.on_stop()
    def test_confirmed_rearm_schedules_paper_runner_automatically(self):
        clock = Mock()
        with patch.dict(LIFECYCLE_GLOBALS, {"Clock": clock}):
            app = LifecycleHarness(self.temp.name)
            app.start_auto_paper_trader = Mock()
            app._schedule_rearmed_paper_runner()

        clock.schedule_once.assert_called_once()
        callback, delay = clock.schedule_once.call_args.args
        self.assertEqual(delay, 0.5)
        app.start_auto_paper_trader.assert_not_called()
        callback(0)
        app.start_auto_paper_trader.assert_called_once_with()

    def test_confirmed_rearm_callback_clears_halt_without_starting_runner(self):
        buttons = []
        session = Mock()
        session.snapshot.return_value = {
            "halted": True,
            "halt_reason": "operator emergency stop",
            "intents": {},
        }
        guard = Mock(held=True)
        app = LifecycleHarness(self.temp.name)
        app.runtime_guard = guard
        app.coordinator_session = session
        app.auto_trader_thread = None
        app._schedule_rearmed_paper_runner = Mock()

        def make_button(**kwargs):
            button = FakeButton(**kwargs)
            buttons.append(button)
            return button

        readiness = Mock()
        globals_patch = {
            "BoxLayout": Mock(return_value=Mock()),
            "Label": Mock(),
            "Button": make_button,
            "Popup": FakePopup,
            "dp": lambda value: value,
            "FONT_NAME": "test-font",
            "assistant_rtl_text": lambda value: value,
            "fa": lambda value: value,
            "fa_plain": lambda value: value,
            "ensure_paper_runner_ready": readiness,
        }
        with patch.dict(LIFECYCLE_GLOBALS, globals_patch):
            app.request_rearm_paper_runner()
            self.assertEqual(len(buttons), 2)
            # The callback resolves module globals when pressed, so keep the
            # injected readiness/UI dependencies patched for the full action.
            buttons[0].press()

        session.rearm_after_operator_stop.assert_called_once_with()
        readiness.assert_called_once_with(guard, session)
        app._schedule_rearmed_paper_runner.assert_not_called()
        self.assertIn("دکمه شروع", app.update_auto_status.call_args.args[0])

    def test_failed_rearm_readiness_rolls_back_halt_and_never_starts(self):
        buttons = []
        session = Mock()
        session.snapshot.return_value = {
            "halted": True,
            "halt_reason": "operator emergency stop",
            "intents": {},
        }
        guard = Mock(held=True)
        app = LifecycleHarness(self.temp.name)
        app.runtime_guard = guard
        app.coordinator_session = session
        app.auto_trader_thread = None
        app._schedule_rearmed_paper_runner = Mock()

        def make_button(**kwargs):
            button = FakeButton(**kwargs)
            buttons.append(button)
            return button

        readiness = Mock(side_effect=RuntimeError("readiness rejected"))
        globals_patch = {
            "BoxLayout": Mock(return_value=Mock()),
            "Label": Mock(),
            "Button": make_button,
            "Popup": FakePopup,
            "dp": lambda value: value,
            "FONT_NAME": "test-font",
            "assistant_rtl_text": lambda value: value,
            "fa": lambda value: value,
            "fa_plain": lambda value: value,
            "ensure_paper_runner_ready": readiness,
        }
        with patch.dict(LIFECYCLE_GLOBALS, globals_patch):
            app.request_rearm_paper_runner()
            buttons[0].press()

        session.rearm_after_operator_stop.assert_called_once_with()
        readiness.assert_called_once_with(guard, session)
        session.emergency_stop.assert_called_once_with("operator emergency stop")
        app._schedule_rearmed_paper_runner.assert_not_called()
        self.assertIn("بازآماده‌سازی انجام نشد", app.update_auto_status.call_args.args[0])

    def test_runtime_lock_failure_prevents_session_initialization(self):
        guard = Mock()
        guard.start.return_value = False
        guard.error = "simulated flock failure"

        with patch.dict(LIFECYCLE_GLOBALS, {"AppRuntimeGuard": Mock(return_value=guard)}) as patched:
            session_factory = Mock()
            patched["TradeCoordinatorSession"] = session_factory
            app = LifecycleHarness(self.temp.name)
            app.on_start()

        self.assertFalse(app.runtime_lock_ready)
        session_factory.assert_not_called()
        self.assertIsNone(app.coordinator_session)
        self.assertEqual(app.runtime_lock_error, "simulated flock failure")

    def test_on_stop_keeps_runtime_lock_when_worker_does_not_exit(self):
        app = LifecycleHarness(self.temp.name)
        app.on_start()
        self.assertTrue(app.runtime_guard.held)

        class StuckWorker:
            alive = True

            def is_alive(self):
                return self.alive

            def join(self, timeout):
                self.join_timeout = timeout

        worker = StuckWorker()
        socket = Mock()
        socket.sock = None
        app.auto_trader_thread = worker
        app.auto_ws = socket

        app.on_stop()
        # A live, explicitly active monitor is retained by the same-process
        # foreground service when the Activity closes or moves away.
        socket.close.assert_not_called()
        self.assertTrue(app.runtime_guard.held)

        # Once the worker is actually stopped, shutdown must close its socket
        # and release the app-wide lock.
        worker.alive = False
        app.on_stop()
        socket.close.assert_called_once_with()
        self.assertFalse(app.runtime_guard.held)

    def test_emergency_stop_closes_and_persists_even_when_worker_is_still_alive(self):
        app = LifecycleHarness(self.temp.name)
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([{
            "symbol": "AAA_USDT", "price": 100, "sma10": 99, "sma20": 98,
            "rsi14": 56, "atr14": 0.8, "signal": "BULLISH",
            "closed_candles": 23, "candle_open_time": 60_000,
            "zone_confirmed": True, "zone_type": "DEMAND",
            "zone_low": 99.4, "zone_high": 99.6,
            "zone_distance_atr": 0.5, "zone_pivot_open_time": 58_000,
            "zone_rejection": True,
            "timeframe_analysis": {"ready": True, "agreement": True,
            "direction": "BULLISH", "entry_trigger": True,
            "15m_confirmation_ready": True,
            "entry_trigger_direction": "BULLISH", "required_minutes": [1, 5, 15],
            "closed_candles": {"1": 1439, "5": 288, "15": 96},
            "signals": {
                "1": "BULLISH", "5": "BULLISH", "15": "BULLISH"},
            "risk_range_by_timeframe": {"5": 1.6}},
        }])
        self.assertIsNotNone(engine.position)

        class SlowWorker:
            def __init__(self):
                self.join_calls = []
            def is_alive(self):
                return True
            def join(self, timeout):
                self.join_calls.append(timeout)

        worker = SlowWorker()
        socket = Mock()
        socket.sock = None
        app.auto_engine = engine
        app.auto_trader_thread = worker
        app.auto_ws = socket

        app.stop_auto_paper_trader()

        self.assertTrue(app.auto_stop_event.is_set())
        socket.close.assert_called_once_with()
        self.assertEqual(worker.join_calls, [0.0, 3.0])
        self.assertTrue(engine.halted)
        self.assertEqual(engine.halt_reason, "EMERGENCY_STOP")
        self.assertIsNone(engine.position)
        self.assertIn("موقعیت مجازی", app.update_auto_status.call_args.args[0])
        state_path = os.path.join(self.temp.name, "paper-engine-state.json")
        with open(state_path, "r", encoding="utf-8") as state_file:
            recovered = PaperTradingEngine.restore_state(json.load(state_file))
        self.assertTrue(recovered.halted)
        self.assertIsNone(recovered.position)
        blocked = recovered.process_scan([{
            "symbol": "AAA_USDT", "price": 101, "sma10": 99, "sma20": 98,
            "rsi14": 56, "atr14": 0.8, "signal": "BULLISH",
            "closed_candles": 21, "candle_open_time": 120_000,
        }])
        self.assertTrue(blocked["halted"])
        self.assertEqual(blocked["halt_reason"], "EMERGENCY_STOP")
        self.assertEqual(blocked["events"], [])
        self.assertIsNone(blocked["open_position"])

    def test_worker_distinguishes_process_restore_from_brief_websocket_reconnect(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn(
            'recovered_position_raw = (\n            engine.position.get("symbol")', source
        )
        self.assertIn(
            'str(recovered_position_raw).strip().upper()', source
        )
        self.assertIn("startup_recovered_open_symbol = recovered_open_symbol", source)
        self.assertIn("nonlocal startup_recovered_open_symbol, reconnect_force_close_symbol", source)
        self.assertIn("startup_recovery_requires_flatten = bool(", source)
        self.assertIn("persisted_state_age_seconds=persisted_state_age", source)
        self.assertIn("is_startup_recovered_position = (", source)
        self.assertIn("and startup_recovery_requires_flatten", source)
        self.assertIn("reconnect_force_close_symbol = (", source)
        self.assertIn("reconnect_age_seconds=position_age", source)
        self.assertIn("position_recovery_requires_flatten(", source)
        self.assertIn("effective_position_risk_gap(", source)
        self.assertIn("coordinator.reconcile_tick(", source)
    def test_paper_trade_history_displays_persisted_utc_entry_and_exit_times(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn('trade.get("entry_time_utc")', source)
        self.assertIn('trade.get("closed_at_utc")', source)
        self.assertIn("سوابق جدید زمان ورود و خروج را ثبت می‌کنند", source)

    def test_paper_trade_ui_explains_target_activates_trailing_instead_of_fixed_exit(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn("آستانه فعال‌سازی تریلینگ", source)
        self.assertIn("الزاماً خروج فوری نیست", source)

    def test_open_position_market_silence_is_checked_independently_of_socket_liveness(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn('market_connection_state = {"opened_at": None, "bypass_proxy": False}', source)
        self.assertIn('position_market = market_status.get(position_symbol, {})', source)
        self.assertIn("position_age > MAX_CONTINUOUS_RECONNECT_SECONDS", source)
        self.assertIn("MAX_CONTINUOUS_RECONNECT_SECONDS", source)
        self.assertIn("engine.halt_for_data_gap(", source)
        self.assertIn('current_position.get("stop")', source)
        self.assertIn("position market stale; protective gap close failed", source)
        self.assertIn("شبیه‌ساز متوقف شد", source)


    def test_market_silence_watchdog_belongs_to_shared_socket_owner(self):
        main_source = MAIN_SOURCE.read_text(encoding="utf-8")
        worker_source = Path("market_data_worker.py").read_text(encoding="utf-8")
        self.assertNotIn("monitor_stream_silence", main_source)
        self.assertNotIn("TradeStreamWatchdog", main_source)
        self.assertIn("TradeStreamWatchdog", worker_source)
        self.assertIn("trade_silence_timeout=45.0", worker_source)
        self.assertIn("self.trade_watchdog.connected()", worker_source)
        self.assertIn("self.trade_watchdog.mark_valid_trade()", worker_source)
        self.assertIn("self.trade_watchdog.is_stale()", worker_source)
        self.assertIn("market_data_silence_warning=True", worker_source)
        self.assertIn('"ping_interval": 30', worker_source)
        self.assertIn('"ping_timeout": 20', worker_source)
    def test_websocket_close_callback_records_close_reason_for_diagnostics(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        start = source.index("            def on_close(ws, close_status_code, close_message):")
        end = source.index("\n            scan_stop = threading.Event()", start)
        close_callback = source[start:end]
        self.assertIn("close_status_code", close_callback)
        self.assertIn("last_stream_error=detail", close_callback)
        self.assertIn("websocket_closed:", close_callback)

    def test_repeated_start_does_not_reset_health_of_running_worker(self):
        app = LifecycleHarness(self.temp.name)
        worker = Mock()
        worker.is_alive.return_value = True
        app.auto_trader_thread = worker
        app.auto_health = {"health_state": "ACTIVE", "selected_symbol_trade_count": 7}

        app.start_auto_paper_trader()

        self.assertEqual(app.auto_health["health_state"], "ACTIVE")
        self.assertEqual(app.auto_health["selected_symbol_trade_count"], 7)
        app.update_auto_status.assert_called_once()

    def test_start_paper_does_not_reuse_worker_after_stop_was_requested(self):
        app = LifecycleHarness(self.temp.name)
        worker = Mock()
        worker.is_alive.return_value = True
        app.auto_trader_thread = worker
        app.auto_engine = Mock()
        app.auto_stop_event.set()

        app.start_auto_paper_trader()

        app.auto_engine.set_entries_paused.assert_not_called()
        app.update_auto_status.assert_called_once()
        self.assertIn("در حال توقف", app.update_auto_status.call_args.args[0])

    def test_start_paper_does_not_unpause_an_emergency_halted_engine(self):
        app = LifecycleHarness(self.temp.name)
        worker = Mock()
        worker.is_alive.return_value = True
        app.auto_trader_thread = worker
        app.auto_stop_event.clear()
        engine = PaperTradingEngine(capital=8)
        engine.emergency_close()
        app.auto_engine = engine

        app.start_auto_paper_trader()

        self.assertTrue(engine.halted)
        self.assertEqual(engine.halt_reason, "EMERGENCY_STOP")
        self.assertIn("قفل ایمنی", app.update_auto_status.call_args.args[0])

    def test_read_only_start_does_not_reuse_stopping_paper_worker(self):
        app = LifecycleHarness(self.temp.name)
        app.start_read_only_market_data = LIFECYCLE_GLOBALS["start_read_only_market_data"].__get__(app, LifecycleHarness)
        worker = Mock()
        worker.is_alive.return_value = True
        app.auto_trader_thread = worker
        app.auto_engine = Mock()
        app.auto_stop_event.set()

        app.start_read_only_market_data()

        app.auto_engine.set_entries_paused.assert_not_called()
        self.assertIsNone(getattr(app, "read_only_market_data_thread", None))
        self.assertIn("در حال توقف", app.update_auto_status.call_args.args[0])

    def test_read_only_start_does_not_treat_stopping_data_worker_as_active(self):
        app = LifecycleHarness(self.temp.name)
        app.start_read_only_market_data = LIFECYCLE_GLOBALS["start_read_only_market_data"].__get__(app, LifecycleHarness)
        worker_thread = Mock()
        worker_thread.is_alive.return_value = True
        worker = Mock()
        worker.stop_event = threading.Event()
        worker.stop_event.set()
        worker.status.return_value = {"worker_phase": "stopping"}
        app.read_only_market_data_thread = worker_thread
        app.read_only_market_data_worker = worker

        app.start_read_only_market_data()

        app.update_auto_status.assert_called_once()
        self.assertIn("در حال خروج", app.update_auto_status.call_args.args[0])


    def test_independent_read_only_worker_is_recognized_on_resume(self):
        path = os.path.join(self.temp.name, "market-monitor-intent.json")
        save_market_monitor_intent(path, "BTC_USDT", mode="read_only")
        app = LifecycleHarness(self.temp.name)
        live_data_thread = Mock()
        live_data_thread.is_alive.return_value = True
        app.read_only_market_data_thread = live_data_thread
        app.start_read_only_market_data = Mock()
        app._start_order_book_polling_if_verified = Mock()
        app._schedule_startup_connection_check = Mock()

        app.on_resume()

        app.start_read_only_market_data.assert_not_called()
        app._schedule_startup_connection_check.assert_called_once_with(0.5)
    def test_read_only_start_uses_server_feed_without_local_candle_fallback(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        start = source.index("    def start_read_only_market_data(self):")
        end = source.index("\n    def stop_read_only_market_data", start)
        method = source[start:end]
        self.assertIn('persist_intent("read_only")', method)
        self.assertIn('persist_intent("paper_monitor")', method)
        self.assertIn("ServerCandleFeed(", method)
        self.assertNotIn("load_candle_cache(", method)
        self.assertNotIn("load_latest_contiguous_candles(", method)
        self.assertNotIn("ReadOnlyMarketDataWorker(", method)

    def test_read_only_collector_does_not_open_duplicate_stream_with_paper_runner(self):
        app = LifecycleHarness(self.temp.name)
        app.start_read_only_market_data = LIFECYCLE_GLOBALS["start_read_only_market_data"].__get__(app, LifecycleHarness)
        active_paper_thread = Mock()
        active_paper_thread.is_alive.return_value = True
        app.auto_trader_thread = active_paper_thread

        app.start_read_only_market_data()

        app.update_auto_status.assert_called_once()
        self.assertIn("اتصال تکراری", app.update_auto_status.call_args.args[0])
        self.assertIsNone(getattr(app, "read_only_market_data_thread", None))

    def test_read_only_mode_reuses_paper_stream_and_pauses_new_entries(self):
        app = LifecycleHarness(self.temp.name)
        app.start_read_only_market_data = LIFECYCLE_GLOBALS["start_read_only_market_data"].__get__(app, LifecycleHarness)
        active_paper_thread = Mock()
        active_paper_thread.is_alive.return_value = True
        app.auto_trader_thread = active_paper_thread
        app.auto_engine = Mock()
        app._persist_paper_engine_state = Mock()

        app.start_read_only_market_data()

        app.auto_engine.set_entries_paused.assert_called_once_with(True)
        app._persist_paper_engine_state.assert_called_once_with(app.auto_engine)
        self.assertTrue(app.read_only_shared_stream_mode)
        self.assertIsNone(getattr(app, "read_only_market_data_thread", None))
        intent = load_market_monitor_intent(
            os.path.join(self.temp.name, "market-monitor-intent.json")
        )
        self.assertEqual(intent["mode"], "paper_monitor")
        self.assertIn("اتصال تکراری ساخته نشد", app.update_auto_status.call_args.args[0])

    def test_start_paper_button_explicitly_resumes_entries_on_existing_stream(self):
        app = LifecycleHarness(self.temp.name)
        active_paper_thread = Mock()
        active_paper_thread.is_alive.return_value = True
        app.auto_trader_thread = active_paper_thread
        app.auto_engine = Mock()
        app._persist_paper_engine_state = Mock()
        app.read_only_shared_stream_mode = True

        app.start_auto_paper_trader()

        app.auto_engine.set_entries_paused.assert_called_once_with(False)
        app._persist_paper_engine_state.assert_called_once_with(app.auto_engine)
        self.assertFalse(app.read_only_shared_stream_mode)

    def test_stop_shared_read_only_mode_keeps_stream_and_entry_pause(self):
        app = LifecycleHarness(self.temp.name)
        active_paper_thread = Mock()
        active_paper_thread.is_alive.return_value = True
        app.auto_trader_thread = active_paper_thread
        app.read_only_shared_stream_mode = True
        app.auto_engine = Mock()

        result = app.stop_read_only_market_data()

        self.assertFalse(result)
        self.assertTrue(app.read_only_shared_stream_mode)
        app.auto_engine.set_entries_paused.assert_not_called()
        intent = load_market_monitor_intent(
            os.path.join(self.temp.name, "market-monitor-intent.json")
        )
        self.assertEqual(intent["mode"], "paper_monitor")
        self.assertIn("ورودهای جدید همچنان قفل", app.update_auto_status.call_args.args[0])

    def test_start_gate_blocks_worker_when_runtime_lock_is_not_held(self):
        app = LifecycleHarness(self.temp.name)
        app.runtime_guard = Mock(held=False)
        app.coordinator_session = Mock()

        app.start_auto_paper_trader()

        app.update_auto_status.assert_called_once()
        self.assertIn("شروع شبیه‌ساز مسدود شد", app.update_auto_status.call_args.args[0])
        self.assertIsNone(app.auto_trader_thread)

    def test_persisted_state_is_readable_after_clean_restart(self):
        app = LifecycleHarness(self.temp.name)
        app.on_start()
        self.assertIsNotNone(app.coordinator_session)
        app.on_stop()

        recovered = TradeCoordinatorSession(
            os.path.join(self.temp.name, "trade-state.json"),
            max_open_positions=1,
        )
        snapshot = recovered.snapshot()
        self.assertIs(snapshot["halted"], False)
        self.assertEqual(snapshot["intents"], {})


    def test_concurrent_paper_state_persistence_is_serialized_and_atomic(self):
        app = LifecycleHarness(self.temp.name)
        engine = PaperTradingEngine(capital=8)
        errors = []

        def persist_many():
            try:
                for _ in range(25):
                    app._persist_paper_engine_state(engine)
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=persist_many) for _ in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15.0)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        state_path = os.path.join(self.temp.name, "paper-engine-state.json")
        with open(state_path, "r", encoding="utf-8") as state_file:
            restored = PaperTradingEngine.restore_state(json.load(state_file))
        self.assertEqual(restored.cash, engine.cash)
        self.assertFalse(os.path.exists(state_path + ".tmp"))



    def test_shutdown_persists_open_paper_position_for_tick_recovery(self):
        app = LifecycleHarness(self.temp.name)
        app.on_start()
        engine = PaperTradingEngine(capital=8)
        engine.process_scan([{
            "symbol": "AAA_USDT", "price": 100, "sma10": 99, "sma20": 98,
            "rsi14": 56, "atr14": 0.8, "signal": "BULLISH",
            "closed_candles": 23, "candle_open_time": 60_000,
            "zone_confirmed": True, "zone_type": "DEMAND",
            "zone_low": 99.4, "zone_high": 99.6,
            "zone_distance_atr": 0.5, "zone_pivot_open_time": 58_000,
            "zone_rejection": True,
            "timeframe_analysis": {"ready": True, "agreement": True,
            "direction": "BULLISH", "entry_trigger": True,
            "15m_confirmation_ready": True,
            "entry_trigger_direction": "BULLISH", "required_minutes": [1, 5, 15],
            "closed_candles": {"1": 1439, "5": 288, "15": 96},
            "signals": {
                "1": "BULLISH", "5": "BULLISH", "15": "BULLISH"},
            "risk_range_by_timeframe": {"5": 1.6}},
        }])
        self.assertIsNotNone(engine.position)
        app.auto_engine = engine

        app.on_stop()

        state_path = os.path.join(self.temp.name, "paper-engine-state.json")
        with open(state_path, "r", encoding="utf-8") as state_file:
            recovered = PaperTradingEngine.restore_state(json.load(state_file))
        self.assertEqual(recovered.position["symbol"], "AAA_USDT")
        self.assertFalse(recovered.halted)
        self.assertFalse(os.path.exists(state_path + ".tmp"))

    def test_ui_emergency_stop_persists_coordinator_halt_across_app_restart(self):
        first = LifecycleHarness(self.temp.name)
        first.on_start()
        self.assertIsNotNone(first.coordinator_session)
        self.assertFalse(first.coordinator_session.snapshot()["halted"])

        first.stop_auto_paper_trader()
        self.assertTrue(first.coordinator_session.snapshot()["halted"])
        first.on_stop()
        self.assertFalse(first.runtime_guard.held)

        restarted = LifecycleHarness(self.temp.name)
        restarted.on_start()
        self.assertIsNotNone(restarted.coordinator_session)
        self.assertTrue(restarted.coordinator_session.snapshot()["halted"])
        self.assertIn("PaperRunnerGateError", restarted.coordinator_session_error)
        with self.assertRaisesRegex(Exception, "persistent emergency stop"):
            ensure_paper_runner_ready(restarted.runtime_guard, restarted.coordinator_session)
        restarted.on_stop()
        self.assertFalse(restarted.runtime_guard.held)


    def test_shutdown_persistence_failure_latches_durable_coordinator_halt(self):
        app = LifecycleHarness(self.temp.name)
        app.on_start()
        self.assertIsNotNone(app.coordinator_session)
        app.auto_engine = Mock()
        app._persist_paper_engine_state = Mock(
            side_effect=OSError("simulated disk write failure")
        )

        app.on_stop()

        state = app.coordinator_session.snapshot()
        self.assertTrue(state["halted"])
        self.assertIn("persistence", state["halt_reason"].lower())
        self.assertTrue(any(
            "ذخیره" in str(call.args[0]) or "persist" in str(call.args[0]).lower()
            for call in app.update_auto_status.call_args_list
        ))
        self.assertFalse(app.runtime_guard.held)



    def test_paper_engine_consumes_shared_read_only_socket_without_handoff(self):
        source = Path("main.py").read_text(encoding="utf-8")
        worker_start = source.index("    def _paper_stream_worker(self, symbol, builder, engine):")
        worker_end = source.index("\n    def ", worker_start + 10)
        worker = source[worker_start:worker_end]
        self.assertIn("shared_market_worker.set_subscription_symbols", worker)
        self.assertIn("shared_market_worker.add_event_listener", worker)
        self.assertIn("shared_market_worker.remove_event_listener", worker)
        self.assertIn("shared_event_queue", worker)
        self.assertIn("shared_market_worker.stop", worker)
        self.assertNotIn("app.connect(", worker)
        self.assertNotIn("websocket.WebSocket(", worker)
    def test_open_position_tick_state_is_checkpointed_even_without_exit_event(self):
        source = Path("main.py").read_text(encoding="utf-8")
        tick_at = source.index("tick_event = coordinator.reconcile_tick(")
        checkpoint_at = source.index("if tick_event or tick_checkpoint_due:", tick_at)
        persist_at = source.index("self._persist_paper_engine_state(engine)", checkpoint_at)
        close_branch_at = source.index("if tick_event:", persist_at)
        self.assertLess(tick_at, checkpoint_at)
        self.assertLess(checkpoint_at, persist_at)
        self.assertLess(persist_at, close_branch_at)
        checkpoint_block = source[tick_at:close_branch_at]
        self.assertIn("engine.position is not None", checkpoint_block)
        self.assertIn("_last_paper_position_checkpoint", checkpoint_block)
        self.assertIn(">= 1.0", checkpoint_block)

if __name__ == "__main__":
    unittest.main()
