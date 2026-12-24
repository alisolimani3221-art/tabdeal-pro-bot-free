"""Sticky Android standby service for market collection after the UI process dies.

The app process remains the primary WebSocket owner while its heartbeat is fresh.
After that process disappears, this separate Android process acquires the shared
file lease and continues read-only candle collection into the same SQLite archive.
"""
import json
import os
import threading
import time
import traceback

from jnius import autoclass

from candle_archive import load_latest_contiguous_candles
from market_candles import TradeCandleBuilder
from market_data_worker import ReadOnlyMarketDataWorker
from market_stream_lease import MarketStreamLease


HEARTBEAT_STALE_SECONDS = 12.0
POLL_SECONDS = 2.0


def _user_data_dir():
    argument = os.environ.get("PYTHON_SERVICE_ARGUMENT", "").strip()
    if argument:
        try:
            value = json.loads(argument)
            if isinstance(value, dict):
                argument = str(value.get("user_data_dir", "")).strip()
            else:
                argument = str(value).strip()
        except (TypeError, ValueError):
            pass
        if argument and os.path.isdir(argument):
            return argument
    private = os.environ.get("ANDROID_PRIVATE", "").strip()
    candidates = []
    if private:
        candidates.extend((private, os.path.join(private, "app"),
                           os.path.dirname(private),
                           os.path.join(os.path.dirname(private), "app")))
    for candidate in candidates:
        if os.path.isfile(os.path.join(candidate, "market-service-config.json")):
            return candidate
    raise RuntimeError("market service config directory could not be resolved")


def _read_config(directory):
    path = os.path.join(directory, "market-service-config.json")
    with open(path, "r", encoding="utf-8") as stream:
        value = json.load(stream)
    required = ("symbol", "archive_path", "cache_path", "heartbeat_path",
                "lock_path", "stop_path")
    if not isinstance(value, dict) or any(not value.get(key) for key in required):
        raise ValueError("market service config is incomplete")
    return value


def _heartbeat_is_fresh(path):
    try:
        age = max(0.0, time.time() - os.path.getmtime(path))
        return age <= HEARTBEAT_STALE_SECONDS
    except OSError:
        return False


def _write_status(directory, state, detail="", telemetry=None):
    path = os.path.join(directory, "market-service-status.json")
    temp = path + ".tmp"
    payload = {
        "state": str(state)[:48],
        "detail": str(detail)[:180],
        "updated_at_ms": int(time.time() * 1000),
        "process_id": os.getpid(),
    }
    if isinstance(telemetry, dict):
        allowed = (
            "worker_phase", "websocket_connected", "received_messages",
            "valid_market_trades", "valid_broadcast_trades",
            "last_message_received_at_ms", "last_valid_trade_at_ms",
            "last_valid_broadcast_trade_at_ms", "closed_candles",
            "durable_candle_count", "connection_attempts",
            "successful_connections", "last_error", "last_close_code",
            "last_close_reason", "last_close_origin",
        )
        for key in allowed:
            value = telemetry.get(key)
            if isinstance(value, (str, int, float, bool)) or value is None:
                payload[key] = value if not isinstance(value, str) else value[:180]
    try:
        with open(temp, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except OSError:
        pass


def _acquire_wake_lock():
    try:
        service = autoclass("org.kivy.android.PythonService").mService
        context = service.getApplicationContext()
        power = context.getSystemService("power")
        manager = autoclass("android.os.PowerManager")
        lock = power.newWakeLock(
            manager.PARTIAL_WAKE_LOCK,
            "FuturesAnalyzer:MarketDataStandby",
        )
        lock.setReferenceCounted(False)
        lock.acquire()
        return lock
    except Exception:
        return None


def _release_wake_lock(lock):
    if lock is None:
        return
    try:
        if lock.isHeld():
            lock.release()
    except Exception:
        pass


def _make_worker(config, on_health=None):
    symbol = str(config["symbol"]).upper()
    builder = TradeCandleBuilder(symbol, max_candles=2000)
    try:
        restored = load_latest_contiguous_candles(
            config["archive_path"], symbol, int(time.time() * 1000),
            interval_ms=builder.interval_ms, limit=builder.closed.maxlen,
        )
        if restored:
            builder.restore_closed_candles(restored)
    except Exception:
        # Keep collection read-only; a bad archive must not create synthetic bars.
        pass
    worker = ReadOnlyMarketDataWorker(
        symbol, config["archive_path"], cache_path=config["cache_path"],
        on_health=on_health,
    )
    worker.builder = builder
    worker.sync_builder_snapshot()
    return worker


def main():
    directory = _user_data_dir()
    config = _read_config(directory)
    stop_event = threading.Event()
    wake_lock = _acquire_wake_lock()
    worker = None
    lease = None
    monitor = None
    _write_status(directory, "standby_waiting_for_app")
    try:
        while not stop_event.is_set():
            config = _read_config(directory)
            if os.path.exists(config["stop_path"]):
                _write_status(directory, "stopped_by_app")
                break
            if _heartbeat_is_fresh(config["heartbeat_path"]):
                _write_status(directory, "app_process_alive")
                stop_event.wait(POLL_SECONDS)
                continue

            lease = MarketStreamLease(config["lock_path"])
            if not lease.acquire(stop_event=stop_event, timeout=1.0):
                continue
            # Recheck after taking the lock to close the app-restart race.
            if _heartbeat_is_fresh(config["heartbeat_path"]) or os.path.exists(config["stop_path"]):
                lease.release()
                lease = None
                continue

            last_status_write = {"at": 0.0, "state": ""}

            def publish_worker_health(health):
                now = time.monotonic()
                connected = bool(health.get("websocket_connected"))
                trades = int(health.get("valid_market_trades", 0) or 0)
                if not connected:
                    state = "collector_reconnecting"
                elif trades > 0:
                    state = "collecting_market_data"
                else:
                    state = "connected_waiting_for_trade"
                if state != last_status_write["state"] or now - last_status_write["at"] >= 5.0:
                    _write_status(directory, state, telemetry=health)
                    last_status_write["at"] = now
                    last_status_write["state"] = state

            worker = _make_worker(config, on_health=publish_worker_health)
            _write_status(directory, "collector_connecting", telemetry=worker.status())

            def watch_app():
                while not stop_event.wait(POLL_SECONDS):
                    if (os.path.exists(config["stop_path"])
                            or _heartbeat_is_fresh(config["heartbeat_path"])):
                        worker.stop(reason="app_process_returned")
                        return

            monitor = threading.Thread(
                target=watch_app, name="MarketServiceAppWatchdog", daemon=True
            )
            monitor.start()
            try:
                worker.run()
            finally:
                stop_event.set()
                if monitor is not None and monitor.is_alive():
                    monitor.join(timeout=2.0)
                if lease is not None:
                    lease.release()
                    lease = None
                worker = None
                stop_event.clear()
            if os.path.exists(config["stop_path"]):
                _write_status(directory, "stopped_by_app")
                break
            if _heartbeat_is_fresh(config["heartbeat_path"]):
                _write_status(directory, "app_process_alive")
            else:
                _write_status(directory, "collector_restarting")
    except BaseException as exc:
        _write_status(directory, "service_error",
                      "{}: {}".format(type(exc).__name__, str(exc)))
        try:
            with open(os.path.join(directory, "market-service-error.log"),
                      "a", encoding="utf-8") as stream:
                stream.write(traceback.format_exc() + "\n")
        except OSError:
            pass
        raise
    finally:
        if worker is not None:
            try:
                worker.stop(reason="market_service_shutdown")
            except Exception:
                pass
        if lease is not None:
            lease.release()
        _release_wake_lock(wake_lock)


if __name__ == "__main__":
    try:
        from jnius import autoclass
        python_service = autoclass("org.kivy.android.PythonService")
        if python_service.mService is not None:
            python_service.mService.setAutoRestartService(True)
    except Exception:
        pass
    main()
