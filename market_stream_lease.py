"""Cross-process exclusive ownership for the single Tabdeal market WebSocket."""
import fcntl
import os
import time


class MarketStreamLease:
    """Hold an advisory OS file lock while one process owns the market stream."""

    def __init__(self, path):
        if not isinstance(path, str) or not path:
            raise ValueError("market stream lock path must be nonempty")
        self.path = path
        self._handle = None
        self.acquired = False

    def acquire(self, stop_event=None, timeout=None, poll_interval=0.25):
        if self.acquired:
            return True
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        self._handle = open(self.path, "a+", encoding="utf-8")
        started = time.monotonic()
        while stop_event is None or not stop_event.is_set():
            try:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.acquired = True
                return True
            except BlockingIOError:
                if timeout is not None and time.monotonic() - started >= max(0.0, float(timeout)):
                    self._close_handle()
                    return False
                if stop_event is not None:
                    stop_event.wait(max(0.05, float(poll_interval)))
                else:
                    time.sleep(max(0.05, float(poll_interval)))
            except BaseException:
                self._close_handle()
                raise
        self._close_handle()
        return False

    def release(self):
        if self._handle is None:
            self.acquired = False
            return
        try:
            if self.acquired:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.acquired = False
            self._close_handle()

    def _close_handle(self):
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("could not acquire market stream lease")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False


def run_worker_with_market_stream_lease(worker, lock_path, acquire_timeout=None):
    """Run a ReadOnlyMarketDataWorker only while this process owns the sole stream lease."""
    lease = MarketStreamLease(lock_path)
    try:
        acquired = lease.acquire(
            stop_event=getattr(worker, "stop_event", None),
            timeout=acquire_timeout,
        )
    except Exception as exc:
        try:
            worker._publish(
                worker_phase="unavailable",
                last_error="market_stream_lease_error: {}".format(type(exc).__name__),
                worker_exit_reason="market_stream_lease_error",
            )
        except Exception:
            pass
        return False
    if not acquired:
        try:
            worker._publish(
                worker_phase="blocked_stream_owner",
                last_error="market_stream_lease_not_acquired",
                worker_exit_reason="market_stream_lease_not_acquired",
            )
        except Exception:
            pass
        return False
    try:
        worker.run()
        return True
    finally:
        lease.release()
