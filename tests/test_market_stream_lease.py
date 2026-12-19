import os
import tempfile
import threading
import unittest

from market_stream_lease import MarketStreamLease, run_worker_with_market_stream_lease


class DummyWorker:
    def __init__(self):
        self.stop_event = threading.Event()
        self.ran = False
        self.published = []

    def run(self):
        self.ran = True

    def _publish(self, **values):
        self.published.append(values)


class MarketStreamLeaseTests(unittest.TestCase):
    def test_only_one_process_handle_can_own_stream_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "market-stream.lock")
            first = MarketStreamLease(path)
            second = MarketStreamLease(path)
            self.assertTrue(first.acquire(timeout=0))
            self.assertFalse(second.acquire(timeout=0))
            first.release()
            self.assertTrue(second.acquire(timeout=0))
            second.release()

    def test_stopped_waiter_does_not_acquire_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            stop = threading.Event()
            stop.set()
            lease = MarketStreamLease(os.path.join(directory, "lock"))
            self.assertFalse(lease.acquire(stop_event=stop, timeout=1))
            self.assertFalse(lease.acquired)

    def test_worker_runs_only_inside_lease_and_releases_after_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "market-stream.lock")
            worker = DummyWorker()
            self.assertTrue(run_worker_with_market_stream_lease(worker, path))
            self.assertTrue(worker.ran)
            next_owner = MarketStreamLease(path)
            self.assertTrue(next_owner.acquire(timeout=0))
            next_owner.release()

    def test_worker_stop_while_waiting_does_not_run(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "market-stream.lock")
            owner = MarketStreamLease(path)
            self.assertTrue(owner.acquire(timeout=0))
            worker = DummyWorker()
            worker.stop_event.set()
            self.assertFalse(run_worker_with_market_stream_lease(worker, path))
            self.assertFalse(worker.ran)
            self.assertTrue(worker.published)
            owner.release()


if __name__ == "__main__":
    unittest.main()
