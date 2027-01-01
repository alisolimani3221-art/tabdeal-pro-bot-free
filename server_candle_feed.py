"""Server-only BTC candle client.

The Android process talks only to the isolated Cloudflare Worker. It never
opens a Tabdeal WebSocket and never falls back to local candle archives.
"""
import math
import threading
import time

import requests

from candle_history import validate_closed_candles
from market_candles import TradeCandleBuilder

WORKER_BASE_URL = "https://tabdeal-btc-candle-ingest-staging.alisolimani3221.workers.dev"
POLL_INTERVAL_SECONDS = 3.0
REQUEST_TIMEOUT = (5.0, 10.0)
MAX_CANDLES = 500
REQUIRED_CANDLES = 23


def _positive(value, field):
    if isinstance(value, bool):
        raise ValueError(field + " must be positive and finite")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(field + " must be positive and finite")
    if not math.isfinite(number) or number <= 0:
        raise ValueError(field + " must be positive and finite")
    return number


def _integer(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(field + " must be a positive integer")
    return value


class ServerCandleFeed:
    """Poll and validate server candles; local archives are never a data source."""

    def __init__(self, symbol="BTC_USDT", base_url=WORKER_BASE_URL,
                 builder=None, on_health=None, poll_interval=POLL_INTERVAL_SECONDS,
                 request_get=None, clock_ms=None, sleep=None):
        if not isinstance(symbol, str) or not symbol.endswith("_USDT"):
            raise ValueError("symbol must be an exchange-native USDT futures symbol")
        self.symbol = symbol.upper()
        if self.symbol != "BTC_USDT":
            raise ValueError("the configured server candle Worker currently serves BTC_USDT only")
        self.base_url = str(base_url).rstrip("/")
        self.builder = builder or TradeCandleBuilder(self.symbol, max_candles=2000)
        if self.builder.symbol != self.symbol:
            raise ValueError("builder symbol mismatch")
        self.on_health = on_health
        self.poll_interval = float(poll_interval)
        if not math.isfinite(self.poll_interval) or not 1 <= self.poll_interval <= 30:
            raise ValueError("poll_interval must be between 1 and 30 seconds")
        self.request_get = request_get or requests.get
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self.sleep = sleep or time.sleep
        self.stop_event = threading.Event()
        self._lock = threading.RLock()
        self._health = {
            "mode": "server_only_candles",
            "worker_phase": "idle",
            "symbol": self.symbol,
            "server_only": True,
            "websocket_connected": False,
            "upstream_connected": False,
            "ready": False,
            "builder_ready": False,
            "closed_candles": 0,
            "durable_candle_count": 0,
            "valid_market_trades": 0,
            "received_messages": 0,
            "last_error": "",
            "last_success_ms": None,
            "last_request_started_ms": None,
            "last_request_completed_ms": None,
            "last_http_request_duration_ms": None,
            "last_request_exception_type": "",
            "request_timeout_connect_seconds": REQUEST_TIMEOUT[0],
            "request_timeout_read_seconds": REQUEST_TIMEOUT[1],
            "server_time_ms": None,
            "last_trade_time_ms": None,
            "last_price": None,
            "forming_candle": None,
            "required_closed_candles": REQUIRED_CANDLES,
            "contiguous_closed_candles": 0,
            "worker_started_at_ms": self.clock_ms(),
            "live_orders": False,
            "paper_execution": False,
        }

    def _request_json(self, path):
        response = self.request_get(
            self.base_url + path,
            headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "User-Agent": "TabdealFuturesAnalyzer/1.171 (Android; atomic server snapshot)",
            },
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Worker response must be a JSON object")
        return payload

    def _set_health(self, values):
        with self._lock:
            self._health.update(values)
            snapshot = dict(self._health)
        if callable(self.on_health):
            try:
                self.on_health(snapshot)
            except Exception:
                pass
        return snapshot

    def _publish(self, **values):
        return self._set_health(values)

    def status(self):
        with self._lock:
            return dict(self._health)

    def sync_builder_snapshot(self):
        return self.builder.status()

    def flush_closed_candles(self):
        # Server data is authoritative; never write a local archive that could
        # later be mistaken for an alternate trading-data source.
        return 0

    def set_external_candle_consumer(self, enabled=True):
        return bool(enabled)

    def poll_once(self):
        poll_started_ms = int(self.clock_ms())
        snapshot = None
        try:
            # One Durable Object request returns readiness, closed history and
            # the forming candle from the same in-memory/SQLite snapshot.
            # This replaces the former separate /readiness and /candles?interval=1m
            # reads, whose independent snapshots could disagree during rollover.
            snapshot = self._request_json(
                "/v1/markets/{}/snapshot?interval=1m&limit={}".format(
                    self.symbol, MAX_CANDLES
                )
            )
            http_completed_ms = int(self.clock_ms())
            http_duration_ms = max(0, http_completed_ms - poll_started_ms)
            if snapshot.get("symbol") != self.symbol or snapshot.get("interval") != "1m":
                raise ValueError("Worker snapshot symbol/interval mismatch")
            required = snapshot.get("required_closed_candles")
            contiguous = snapshot.get("contiguous_closed_candles")
            if required != REQUIRED_CANDLES or isinstance(contiguous, bool) or not isinstance(contiguous, int):
                raise ValueError("Worker snapshot readiness counts are invalid")
            if snapshot.get("upstream_connected") is not True:
                raise ValueError("server upstream is disconnected")
            snapshot_ready = snapshot.get("ready") is True
            if snapshot.get("ready") not in (True, False):
                raise ValueError("Worker snapshot ready flag is invalid")
            if snapshot_ready and contiguous < REQUIRED_CANDLES:
                raise ValueError("Worker claims ready with fewer than 23 contiguous closed candles")

            raw_rows = snapshot.get("candles")
            if not isinstance(raw_rows, list):
                raise ValueError("Worker snapshot candles field is not a list")
            server_now_ms = _integer(snapshot.get("server_time_ms"), "Worker server time")
            rows = []
            previous_open_ms = None
            current_bucket_open_ms = server_now_ms - (server_now_ms % 60_000)
            for item in raw_rows:
                if not isinstance(item, dict):
                    raise ValueError("closed candle row is not an object")
                open_ms = _integer(item.get("open_time_ms"), "closed candle open time")
                if previous_open_ms is not None and open_ms <= previous_open_ms:
                    raise ValueError(
                        "Worker candle rows must be strictly ascending without duplicates"
                    )
                if open_ms >= current_bucket_open_ms:
                    raise ValueError("Worker snapshot included an unclosed candle")
                previous_open_ms = open_ms
                rows.append([
                    open_ms, item.get("open"), item.get("high"),
                    item.get("low"), item.get("close"), item.get("volume"),
                ])
            closed = validate_closed_candles(
                rows, server_now_ms, interval_ms=60_000, limit=MAX_CANDLES
            )
            if not closed:
                raise ValueError("Worker snapshot contains no validated closed candles")
            if snapshot_ready and len(closed) < REQUIRED_CANDLES:
                raise ValueError(
                    "Worker snapshot history is insufficient: returned {} validated closed candles; 23 required".format(
                        len(closed)
                    )
                )
            if contiguous < len(closed):
                raise ValueError(
                    "Worker contiguous count {} is below {} validated closed rows".format(
                        contiguous, len(closed)
                    )
                )
            last_closed = _integer(closed[-1][0], "last closed candle time")
            reported_last = _integer(
                snapshot.get("last_closed_open_time_ms"),
                "snapshot last closed candle time",
            )
            if last_closed != reported_last:
                raise ValueError("Worker snapshot last-closed timestamp disagrees with returned candles")

            forming = snapshot.get("forming_candle")
            if not isinstance(forming, dict):
                raise ValueError("server did not provide a forming candle")
            forming_open = _integer(forming.get("open_time_ms"), "forming candle time")
            if forming_open != last_closed + 60_000:
                raise ValueError("forming candle is not adjacent to closed history")
            if forming.get("partial") is not False:
                raise ValueError("server forming candle is not certified for this session")
            first_trade_ms = _integer(
                forming.get("first_trade_time_ms"), "forming first trade time"
            )
            forming_last_trade_ms = _integer(
                forming.get("last_trade_time_ms"), "forming last trade time"
            )
            if not (
                forming_open <= first_trade_ms <= forming_last_trade_ms
                < forming_open + 60_000
            ):
                raise ValueError("forming candle trade timestamps are outside its minute")
            open_price = _positive(forming.get("open"), "forming open")
            high = _positive(forming.get("high"), "forming high")
            low = _positive(forming.get("low"), "forming low")
            close = _positive(forming.get("close"), "forming close")
            volume = _positive(forming.get("volume"), "forming volume")
            if low > min(open_price, close) or high < max(open_price, close) or low > high:
                raise ValueError("forming candle OHLC range is inconsistent")
            last_trade_ms = _integer(snapshot.get("last_trade_time_ms"), "last trade time")
            if last_trade_ms != forming_last_trade_ms:
                raise ValueError("Worker live trade timestamp disagrees with forming candle")
            age_ms = server_now_ms - last_trade_ms
            if age_ms < -5_000 or age_ms > 30_000:
                raise ValueError("server live mark is stale or in the future")
            if snapshot.get("upstream_connected") is not True:
                raise ValueError("candle snapshot reports upstream disconnected")
            price = _positive(snapshot.get("last_price"), "server last price")
            if abs(price - close) > max(1e-8, abs(close) * 1e-8):
                raise ValueError("server live price does not match forming candle close")

            with self._lock:
                self.builder.restore_closed_candles(closed)
                self.builder.current = {
                    "open_time": forming_open,
                    "open": open_price,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                    "first_timestamp": first_trade_ms,
                    "last_timestamp": last_trade_ms,
                }
                self.builder.last_timestamp_ms = last_trade_ms
                self.builder.last_sequence = None
                self.builder._current_sequences = set()
                self.builder.discard_next_close = False
                self.builder._restored_partial_bucket = False
                self.builder._preserve_history_after_partial = False
                self.builder._resume_bucket = None
                self.builder._resume_last_timestamp_ms = None
                self.builder._reconnect_warmup_pending = False
                self.builder._fresh_contiguous_required = False
                self.builder._fresh_contiguous_start_open_time = None
                builder_status = self.builder.status()
                builder_ready = builder_status.get("ready") is True
                ready = bool(
                    snapshot_ready and contiguous >= REQUIRED_CANDLES and builder_ready
                )
                if snapshot_ready and not builder_ready:
                    raise ValueError("Worker claims ready but validated snapshot did not produce a ready builder")
                if ready and len(closed) < REQUIRED_CANDLES:
                    raise ValueError("ready snapshot did not contain 23 validated closed candles")

                completed_ms = int(self.clock_ms())
                return self._set_health({
                    "worker_phase": "ready" if ready else "warming_up",
                    "websocket_connected": False,
                    "upstream_connected": True,
                    "ready": ready,
                    "builder_ready": builder_ready,
                    "readiness_reason": "" if ready else "server_history_warming_up:{}/{}".format(
                        min(contiguous, REQUIRED_CANDLES), REQUIRED_CANDLES
                    ),
                    "closed_candles": len(closed),
                    "contiguous_closed_candles": contiguous,
                    "required_closed_candles": required,
                    "last_success_ms": completed_ms,
                    "last_check_ms": completed_ms,
                    "last_poll_duration_ms": max(0, completed_ms - poll_started_ms),
                    "last_request_started_ms": poll_started_ms,
                    "last_request_completed_ms": http_completed_ms,
                    "last_http_request_duration_ms": http_duration_ms,
                    "last_request_exception_type": "",
                    "request_timeout_connect_seconds": REQUEST_TIMEOUT[0],
                    "request_timeout_read_seconds": REQUEST_TIMEOUT[1],
                    "server_time_ms": server_now_ms,
                    "last_trade_time_ms": last_trade_ms,
                    "last_price": price,
                    "forming_candle": dict(forming),
                    "last_error": "",
                    "builder_status": builder_status,
                })
        except Exception as exc:
            failed_ms = int(self.clock_ms())
            http_duration_ms = max(0, failed_ms - poll_started_ms)
            # Fail closed: never expose stale candles or consult a local fallback.
            with self._lock:
                self.builder.current = None
                snapshot_status = self.builder.status()
                return self._set_health({
                    "worker_phase": "server_unavailable",
                    "websocket_connected": False,
                    "upstream_connected": bool(
                        isinstance(snapshot, dict)
                        and snapshot.get("upstream_connected") is True
                    ),
                    "ready": False,
                    "builder_ready": False,
                    "last_error": "{}: {}; request_timeout_config=connect:{}s/read:{}s; elapsed_ms={}".format(
                        type(exc).__name__, str(exc)[:140],
                        REQUEST_TIMEOUT[0], REQUEST_TIMEOUT[1], http_duration_ms,
                    ),
                    "last_check_ms": failed_ms,
                    "last_poll_duration_ms": http_duration_ms,
                    "last_request_started_ms": poll_started_ms,
                    "last_request_completed_ms": failed_ms,
                    "last_http_request_duration_ms": http_duration_ms,
                    "last_request_exception_type": type(exc).__name__,
                    "request_timeout_connect_seconds": REQUEST_TIMEOUT[0],
                    "request_timeout_read_seconds": REQUEST_TIMEOUT[1],
                    "builder_status": snapshot_status,
                })

    def run(self):
        self._set_health({"worker_phase": "connecting"})
        while not self.stop_event.is_set():
            self.poll_once()
            if self.stop_event.wait(self.poll_interval):
                break
        self._set_health({"worker_phase": "stopped", "websocket_connected": False})

    def stop(self, reason="manual_stop"):
        self.stop_event.set()
        self._set_health({
            "worker_phase": "stopping",
            "stop_requested_reason": str(reason or "manual_stop")[:80],
        })
        return True
