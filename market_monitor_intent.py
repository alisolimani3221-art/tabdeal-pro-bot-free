"""Persist the last explicitly selected paper/read-only mode as metadata.

The intent records the desired startup mode: read-only collection, explicitly
started paper simulation, or an explicit stopped state. Read-only collection
never enables entries. Paper mode is restored only when it was explicitly
started before; a clean install defaults to read-only collection.
"""
import json
import os
import re
import tempfile

_SYMBOL = re.compile(r"^[A-Z0-9]+_?USDT$")


def read_only_monitor_intent_mode(paper_worker_active):
    """Persist the real owner mode when the read-only control is selected."""
    if type(paper_worker_active) is not bool:
        raise ValueError("paper_worker_active must be a boolean")
    return "paper_monitor" if paper_worker_active else "read_only"


def save_market_monitor_intent(path, symbol, mode="paper"):
    if not isinstance(path, str) or not path:
        raise ValueError("intent path must be nonempty")
    if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol.strip().upper()):
        raise ValueError("invalid futures symbol")
    if mode not in ("paper", "paper_monitor", "read_only", "stopped"):
        raise ValueError("unsupported market monitor mode")
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    payload = {"schema": 1, "mode": mode, "symbol": symbol.strip().upper()}
    fd, temporary = tempfile.mkstemp(prefix=".monitor-intent-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        flags = getattr(os, "O_DIRECTORY", 0) | os.O_RDONLY
        dir_fd = os.open(directory, flags)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return payload


def load_market_monitor_intent(path):
    try:
        with open(path, "r", encoding="utf-8") as stream:
            payload = json.load(stream)
    except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
        return None
    if (not isinstance(payload, dict) or payload.get("schema") != 1
            or payload.get("mode") not in ("paper", "paper_monitor", "read_only", "stopped")
            or not isinstance(payload.get("symbol"), str)
            or not _SYMBOL.fullmatch(payload["symbol"])):
        return None
    return {
        "schema": 1,
        "mode": payload["mode"],
        "symbol": payload["symbol"],
    }


def clear_market_monitor_intent(path):
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False
