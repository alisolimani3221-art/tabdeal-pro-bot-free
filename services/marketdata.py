"""Sticky Android standby service for server-only candle polling after UI exit.

The app process remains the primary Worker client while its heartbeat is fresh.
After that process disappears, this separate Android process acquires the shared
lease and continues read-only polling of the Cloudflare candle Worker.
"""
import json
import os
import threading
import time
import traceback

from jnius import autoclass

from server_candle_feed import ServerCandleFeed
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
    required = ("symbol", "heartbeat_path", "lock_path", "stop_path")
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
            "worker_phase", "server_only", "websocket_connected",
            "upstream_connected", "ready", "builder_ready",
            "contiguous_closed_candles", "required_closed_candles",
            "last_success_ms", "last_trade_time_ms", "last_price",
            "closed_candles", "last_error",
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
    """Create the same server-only feed used by the foreground app."""
    return ServerCandleFeed(
        str(config["symbol"]).upper(),
        on_health=on_health,
    )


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
                connected = bool(health.get("upstream_connected"))
                ready = bool(health.get("ready"))
                if not connected:
                    state = "server_unavailable"
                elif ready:
                    state = "server_candle_feed_ready"
                else:
                    state = "server_connected_waiting_for_history"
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
