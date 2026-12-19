"""Persist validated one-minute candles for markets seen on the public broadcast."""
import os
import re
import threading
import time

from candle_history import (
    archive_candle_cache, load_candle_cache, save_candle_cache,
    validate_closed_candles,
)
from market_candles import TradeCandleBuilder


class MultiSymbolCandleCache:
    """Side-cache other active symbols; never generates signals or orders."""
    def __init__(self, directory, allowed_symbols, max_symbols=256):
        self.directory = directory
        self.allowed_symbols = {
            value for value in allowed_symbols
            if isinstance(value, str) and re.fullmatch(r"[A-Z0-9]+_USDT", value)
        }
        self.max_symbols = max_symbols
        self.builders = {}
        self.last_saved = {}
        self.lock = threading.RLock()
        os.makedirs(directory, exist_ok=True)

    def set_allowed_symbols(self, symbols):
        """Refresh the active-contract allowlist after exchangeInfo loads."""
        normalized = {
            value for value in symbols
            if isinstance(value, str) and re.fullmatch(r"[A-Z0-9]+_USDT", value)
        }
        with self.lock:
            self.allowed_symbols = normalized

    def _path(self, symbol):
        if symbol not in self.allowed_symbols:
            raise ValueError("symbol is not in the active futures allowlist")
        return os.path.join(self.directory, symbol + ".json")

    def _builder_for(self, symbol, now_ms):
        builder = self.builders.get(symbol)
        if builder is not None:
            return builder
        if len(self.builders) >= self.max_symbols:
            return None
        builder = TradeCandleBuilder(symbol)
        path = self._path(symbol)
        try:
            rows = load_candle_cache(path, symbol, now_ms,
                                     interval_ms=builder.interval_ms,
                                     limit=builder.closed.maxlen)
            if len(rows) >= 20:
                builder.restore_closed_candles(rows)
        except FileNotFoundError:
            pass
        except Exception:
            # Preserve malformed/stale cache bytes for post-mortem inspection.
            # They are not restored into the builder or used for analysis.
            try:
                archive_candle_cache(path, "invalid_cache", now_ms)
            except (OSError, ValueError, TypeError):
                pass
        self.builders[symbol] = builder
        return builder

    def builder_for(self, symbol, now_ms=None):
        """Return a coordinator-compatible adapter for one cached symbol builder."""
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        if not isinstance(symbol, str) or symbol not in self.allowed_symbols:
            raise ValueError("symbol is not in the active futures allowlist")
        with self.lock:
            builder = self._builder_for(symbol, now_ms)
            if builder is None:
                raise RuntimeError("multi-symbol candle builder limit reached")
            return _CachedBuilderAdapter(self, symbol)

    def add_trade(self, trade, now_ms=None):
        if not isinstance(trade, dict):
            return {"accepted": False, "reason": "invalid_trade"}
        symbol = trade.get("symbol")
        if symbol not in self.allowed_symbols:
            return {"accepted": False, "reason": "symbol_not_allowed"}
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        with self.lock:
            builder = self._builder_for(symbol, now_ms)
            if builder is None:
                return {"accepted": False, "reason": "builder_limit"}
            update = builder.add_trade(trade)
            path = self._path(symbol)
            if update.get("gap_detected"):
                # Preserve the invalidated cache for diagnosis; never silently
                # destroy historical candles when continuity is broken.
                try:
                    archive_candle_cache(path, "confirmed_gap", now_ms)
                except (OSError, ValueError, TypeError):
                    pass
                self.last_saved.pop(symbol, None)
            elif update.get("accepted") and builder.closed:
                last_open = builder.closed[-1][0]
                if last_open != self.last_saved.get(symbol):
                    try:
                        rows = validate_closed_candles(
                            list(builder.closed), now_ms,
                            interval_ms=builder.interval_ms,
                            limit=builder.closed.maxlen)
                        if len(rows) >= 20:
                            save_candle_cache(path, symbol, rows)
                            self.last_saved[symbol] = rows[-1][0]
                    except (OSError, ValueError, TypeError):
                        pass
            return {"accepted": bool(update.get("accepted")),
                    "ready": bool(builder.is_ready),
                    "closed_candles": len(builder.closed),
                    "gap_detected": bool(update.get("gap_detected")),
                    "reason": update.get("reason")}


class _CachedBuilderAdapter:
    """Expose the candle-builder API while routing trades through durable cache writes."""
    def __init__(self, cache, symbol):
        self._cache = cache
        self._symbol = symbol

    def add_trade(self, trade):
        if not isinstance(trade, dict) or trade.get("symbol") != self._symbol:
            return {"accepted": False, "reason": "symbol_mismatch"}
        event_time = trade.get("timestamp_ms")
        if isinstance(event_time, bool) or not isinstance(event_time, int):
            event_time = None
        return self._cache.add_trade(trade, now_ms=event_time)

    def finalize_due(self, watermark_ms, grace_ms=30_000):
        # Serialize candle finalization with add_trade() and cache writes. The
        # adapter may be called by the coordinator while the broadcast worker
        # is ingesting another symbol event; mutating the same builder outside
        # this lock could split or lose an OHLCV update at a minute boundary.
        cache = self._cache
        with cache.lock:
            builder = cache.builders[self._symbol]
            result = builder.finalize_due(watermark_ms, grace_ms)
            if result.get("finalized"):
                try:
                    path = cache._path(self._symbol)
                    rows = validate_closed_candles(
                        list(builder.closed), watermark_ms,
                        interval_ms=builder.interval_ms,
                        limit=builder.closed.maxlen,
                    )
                    if len(rows) >= 20 and rows[-1][0] != cache.last_saved.get(self._symbol):
                        save_candle_cache(path, self._symbol, rows)
                        cache.last_saved[self._symbol] = rows[-1][0]
                except (OSError, ValueError, TypeError):
                    pass
            return result

    def reset_after_reconnect(self):
        return self._cache.builders[self._symbol].reset_after_reconnect()

    def __getattr__(self, name):
        return getattr(self._cache.builders[self._symbol], name)
