# v1.77 diagnostic build: keep reported app version aligned with the signed package.
"""Privacy-safe, read-only diagnostics context for the in-app Groq assistant."""

import json
import os
import time

from paper_trader import summarize_closed_trades
from paper_performance_evaluator import evaluate_paper_performance
from multi_timeframe import (
    MIN_CLOSED_CANDLES_BY_TIMEFRAME,
    TRADE_TIMEFRAMES_MINUTES,
)

APP_VERSION = "1.171"

APP_DIAGNOSTIC_KEYS = (
    "website", "market_ping", "market_info", "depth_status", "depth_http",
    "depth_content_type", "market_symbol", "symbol_verified", "depth_diagnostic",
    "market_error", "market_info_error", "analysis_error", "summary_error",
    "ping_error", "bids", "asks", "best_bid", "best_ask", "mid_price",
    "market_price_source", "symbol_count", "orderbook_poll_last_success",
    "orderbook_poll_updates", "orderbook_poll_error",
)
MARKET_KEYS = (
    "symbol", "snapshot_time", "best_bid", "best_ask", "midpoint_estimate",
    "bids", "asks", "data_kind", "sma20", "sma50", "rsi14", "atr14",
    "signal", "closed_candles",
)
TECHNICAL_KEYS = (
    "symbol", "sma10", "sma20", "sma50", "rsi14", "atr14", "signal",
    "trend", "support", "resistance", "data_kind", "candle_count",
)
HEALTH_KEYS = (
    "worker_phase", "websocket_connected", "server_only", "upstream_connected",
    "local_candle_fallback", "android_websocket_disabled", "server_last_price",
    "last_server_trade_time_ms", "server_last_trade_age_seconds",
    "ready", "required_closed_candles", "contiguous_closed_candles",
    "server_snapshot_age_ms", "server_snapshot_success_ms",
    "server_snapshot_recent", "server_snapshot_ready",
    "server_snapshot_upstream_connected", "server_snapshot_poll_duration_ms",
    "retry_attempt", "reconnect_count", "transport_route",
    "tls_trust_source", "tls_android_system_ca_count", "tls_openssl_default_ca_count",
    "tls_certificate_verification", "tls_hostname_verification",
    "tls_ca_bundle_sha256", "tls_ca_cert_count", "tls_ca_crl_count",
    "tls_openssl_version", "tls_verify_code", "tls_verify_message",
    "received_messages", "message_callback_count", "last_message_received_at_ms",
    "last_frame_length", "last_frame_preview", "last_frame_parse_result",
    "last_subscription_sent_at_ms", "last_subscription_symbols_sent",
    "websocket_ping_received", "websocket_pong_received",
    "last_ping_received_at_ms", "last_pong_received_at_ms",
    "valid_market_trades", "last_valid_trade_at_ms", "last_socket_error",
    "last_close_code", "last_close_reason", "last_close_origin", "last_disconnect_at_ms",
    "last_connected_at_ms", "last_reconnect_delay_seconds",
    "connection_attempts", "successful_connections",
    "persisted_position_checkpoint_age_seconds",
    "persisted_position_recovery_requires_flatten",
    "control_messages", "selected_symbol_trade_count",
    "candle_count", "retained_closed_candle_count", "builder_ready", "analysis_required_candles",
    "candle_interval_seconds", "durable_candle_count", "reconnect_partial_buckets_discarded",
    "reconnect_history_clear_count", "reconnect_last_reset_reason",
    "reconnect_last_gap_missing_minutes", "reconnect_last_history_clear_reason",
    "duplicate_sequence_rejections", "older_sequence_rejections",
    "out_of_order_rejections", "last_stream_error",
    "recovered_position_symbol", "recovered_position_symbol_verified",
    "persisted_position_checkpoint_age_seconds",
    "persisted_position_recovery_requires_flatten",
    "subscription_selection_reason",
    "multi_timeframe_ready", "multi_timeframe_agreement",
    "timeframe_history_progress", "subscribed_symbols", "candidate_symbols",
    "last_entry_signal", "last_entry_sma10", "last_entry_sma20",
    "last_entry_rsi14", "last_entry_atr14", "last_entry_zone_type",
    "last_entry_zone_confirmed", "last_entry_zone_rejection",
    "last_entry_eligibility_reason", "last_entry_candidate_count",
    "last_entry_risk_state",
    "last_entry_engine_halted", "last_entry_halt_reason",
    "last_entry_entries_paused", "last_entry_open_position",
    "last_entry_cash", "last_entry_max_trade_loss_usdt",
    "last_entry_daily_loss_limit_usdt",
)
NESTED_KEYS = ("price", "quantity", "qty", "size", "amount", "volume", "time")


def _safe_value(value, depth=0):
    """Keep bounded JSON-like values only; discard arbitrary objects and secrets."""
    if depth > 3:
        return None
    if isinstance(value, str):
        return value[:500]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [
            _safe_value(item, depth + 1)
            for item in value[:10]
            if isinstance(item, (str, int, float, bool, type(None), list, tuple))
        ]
    if isinstance(value, dict):
        return {
            str(key)[:40]: _safe_value(item, depth + 1)
            for key, item in list(value.items())[:10]
            if key in NESTED_KEYS
            and isinstance(item, (str, int, float, bool, type(None), list, tuple))
        }
    return None


def _bounded_mapping(value, allowed_keys):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key in allowed_keys:
        if key in value:
            safe = _safe_value(value[key])
            if safe is not None:
                result[key] = safe
    return result


def _safe_status(value, limit=240):
    if value is None:
        return ""
    return str(value)[:limit]


def _engine_health(app, worker_alive):
    """Classify the engine from socket, selected-symbol, warm-up and scan evidence."""
    lock = getattr(app, "auto_health_lock", None)
    source = getattr(app, "auto_health", {})
    if lock is not None:
        with lock:
            source = dict(source) if isinstance(source, dict) else {}
    else:
        source = dict(source) if isinstance(source, dict) else {}
    result = _bounded_mapping(source, HEALTH_KEYS)
    now = time.monotonic()
    for source_key, output_key in (
        ("last_any_market_trade_at", "last_any_market_trade_age_seconds"),
        ("last_selected_symbol_trade_at", "selected_symbol_trade_age_seconds"),
        ("last_scan_at", "last_scan_age_seconds"),
        ("connected_at", "connected_age_seconds"),
    ):
        stamp = source.get(source_key)
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            age = now - float(stamp)
            result[output_key] = round(max(0.0, age), 1) if age >= 0 else None
        else:
            result[output_key] = None

    server_only = result.get("server_only") is True
    connection_ok = (
        result.get("upstream_connected") is True
        if server_only else result.get("websocket_connected") is True
    )
    selected_age = (
        result.get("server_last_trade_age_seconds")
        if server_only else result["selected_symbol_trade_age_seconds"]
    )
    scan_age = result["last_scan_age_seconds"]
    phase = result.get("worker_phase")
    # on_open initially labels the socket as waiting for its first trade. Once
    # selected-symbol ticks arrive, derive the visible phase from actual builder
    # telemetry so the diagnostic cannot remain stuck on that startup label.
    if (phase == "connected_waiting_for_trade" and connection_ok
            and selected_age is not None and selected_age <= 30
            and result.get("thread_alive", True)):
        closed_count = result.get("candle_count", 0)
        if result.get("builder_ready"):
            phase = "analysis_ready_waiting_for_scan"
        elif isinstance(closed_count, int) and closed_count >= 5:
            phase = "preliminary_monitoring"
        elif isinstance(closed_count, int) and closed_count >= 0:
            phase = "collecting_selected_symbol_candles"
        result["worker_phase"] = phase
    if phase in ("blocked_by_safety", "blocked_by_persisted_state"):
        state = "BLOCKED_BY_SAFETY"
    elif not worker_alive:
        state = "WORKER_STOPPED"
    elif not connection_ok:
        state = "CONNECTING_OR_DISCONNECTED"
    elif selected_age is None:
        state = "WAITING_FOR_SELECTED_SYMBOL_TRADE"
    elif selected_age > 30:
        state = "SELECTED_SYMBOL_STALE"
    elif (server_only and result.get("ready") is not True) or not result.get("builder_ready"):
        state = "WARMING_UP"
    elif scan_age is None:
        state = "WAITING_FOR_FIRST_SCAN"
    elif scan_age > (90 if server_only else 30):
        state = "SCAN_STALE"
    else:
        state = "ACTIVE"
    per_symbol = source.get("per_symbol_health")
    selected_symbol = str(getattr(app, "current_symbol", "")).upper()
    selected_status = (
        per_symbol.get(selected_symbol)
        if isinstance(per_symbol, dict) else None
    )
    if isinstance(selected_status, dict):
        history_ready = selected_status.get("market_history_ready") is True
        if (not history_ready and connection_ok
                and selected_age is not None and selected_age <= 30
                and state not in ("BLOCKED_BY_SAFETY", "WORKER_STOPPED",
                                  "CONNECTING_OR_DISCONNECTED")):
            state = "WARMING_UP"
            result["worker_phase"] = "collecting_one_minute_history"
    result["health_state"] = state
    if isinstance(selected_status, dict):
        builder_status = selected_status.get("builder")
        builder_status = builder_status if isinstance(builder_status, dict) else {}
        # Preserve a bounded, explicit snapshot for the shared-stream view.
        # The complete per-symbol mapping is intentionally not copied into
        # diagnostics because it can contain unbounded or unrelated data.
        snapshot_keys = (
            "gaps", "reconnect_count", "history_clear_count",
            "last_history_clear_reason", "last_gap_missing_minutes",
            "partial_buckets_discarded", "last_reset_reason",
            "reconnect_check_pending", "reconnect_warmup_pending",
            "has_forming_candle", "forming_open_time_ms",
            "last_trade_timestamp_ms",
        )
        result["selected_symbol_builder_status"] = {
            key: _safe_value(builder_status[key])
            for key in snapshot_keys if key in builder_status
        }
        counts = selected_status.get("timeframe_closed_candles")
        counts = counts if isinstance(counts, dict) else {}
        # Readiness is based on the newest contiguous closed suffix, never
        # the retained archive total. Keep the older count only as a fallback
        # for diagnostic snapshots produced before this field existed.
        # Archived/retained candles do not prove a continuous suffix.
        # Missing continuity metadata must remain a hard zero in diagnostics.
        one_minute_count = builder_status.get("contiguous_closed_candles", 0)
        if type(one_minute_count) is int and one_minute_count >= 0:
            result["selected_symbol_contiguous_closed_candles"] = one_minute_count
            result["timeframe_history_progress"] = (
                "1m: {}/23 (contiguous closed candles)"
            ).format(min(one_minute_count, 23))
        result["selected_symbol_builder_ready"] = builder_status.get("ready") is True
        result["selected_symbol_usable_closed_candles"] = builder_status.get(
            "usable_closed_candles", one_minute_count
        )
        result["selected_symbol_fresh_contiguous_required"] = (
            builder_status.get("fresh_contiguous_required") is True
        )
        result["selected_symbol_discard_next_close"] = (
            builder_status.get("discard_next_close") is True
        )
        result["selected_symbol_forming_adjacent"] = (
            builder_status.get("forming_adjacent") is True
        )
        selected_blockers = builder_status.get("ready_blockers")
        if isinstance(selected_blockers, list):
            result["selected_symbol_builder_blockers"] = (
                ",".join(str(item) for item in selected_blockers) or "none"
            )
            result["selected_symbol_ready_blockers"] = selected_blockers[:8]
        # Override the broad worker counter with the selected symbol's actual
        # builder gate so the headline cannot claim readiness prematurely.
        result["builder_ready"] = builder_status.get("ready") is True
    progress = []
    readiness = []
    if isinstance(per_symbol, dict):
        for market in sorted(per_symbol):
            status = per_symbol.get(market)
            builder_status = status.get("builder") if isinstance(status, dict) else None
            counts = status.get("timeframe_closed_candles") if isinstance(status, dict) else None
            counts = counts if isinstance(counts, dict) else {}
            # Never substitute retained archive totals for continuity.
            one = (
                builder_status.get("contiguous_closed_candles", 0)
                if isinstance(builder_status, dict) else 0
            )
            if type(one) is int and one >= 0:
                progress.append("{} 1m={}/23".format(market, min(one, 23)))
            if isinstance(builder_status, dict):
                blockers = builder_status.get("ready_blockers")
                blockers = blockers if isinstance(blockers, list) else []
                usable = builder_status.get("usable_closed_candles", one)
                ready = builder_status.get("ready") is True
                analysis_error = status.get("last_analysis_error") if isinstance(status, dict) else None
                detail = "{}: ready={}, contiguous={}, usable={}, forming={}, adjacent={}, blockers={}".format(
                    market, ready, one, usable,
                    builder_status.get("has_forming_candle"),
                    builder_status.get("forming_adjacent"),
                    ",".join(str(item) for item in blockers) or "none",
                )
                if analysis_error:
                    detail += ", analysis_error=" + str(analysis_error)[:120]
                readiness.append(detail)
    result["per_symbol_candle_progress"] = " | ".join(progress[:5]) if progress else "not recorded"
    result["per_symbol_readiness"] = " | ".join(readiness[:5]) if readiness else "not recorded"
    result["health_state"] = state
    result["thread_alive"] = bool(worker_alive)
    return result


def build_worker_status_line(app):
    """Describe worker liveness separately from verified market-stream health."""
    worker_thread = getattr(app, "auto_trader_thread", None)
    worker_alive = bool(worker_thread is not None and worker_thread.is_alive())
    if not worker_alive:
        return "STOPPED"

    health = _engine_health(app, worker_alive)
    state_labels = {
        "ACTIVE": "فعال",
        "WARMING_UP": "در حال تکمیل تاریخچه کندل",
        "WAITING_FOR_FIRST_SCAN": "آماده تحلیل؛ در انتظار اسکن",
        "analysis_ready_no_candidates": "تحلیل آماده؛ فعلاً نامزد ورود ندارد",
        "SCAN_STALE": "اسکن قدیمی",
        "SELECTED_SYMBOL_STALE": "داده نماد انتخابی قدیمی",
        "WAITING_FOR_SELECTED_SYMBOL_TRADE": "در انتظار معامله نماد انتخابی",
        "CONNECTING_OR_DISCONNECTED": "در حال اتصال یا اتصال قطع",
        "BLOCKED_BY_SAFETY": "مسدود با قفل ایمنی",
        "WORKER_STOPPED": "متوقف",
    }
    state = health.get("health_state", "UNKNOWN")
    state_text = state_labels.get(state, state)
    if health.get("server_only") is True:
        connection_text = "متصل" if health.get("upstream_connected") else "قطع/درحال اتصال"
        return "ALIVE؛ سلامت داده سرور: {}؛ اتصال Worker: {}؛ منبع: فقط سرور؛ مرحله: {}".format(
            state_text, connection_text, str(health.get("worker_phase") or "نامشخص")[:64]
        )
    socket_text = "متصل" if health.get("websocket_connected") else "قطع/درحال اتصال"
    phase = str(health.get("worker_phase") or "نامشخص")[:64]
    return "ALIVE؛ سلامت جریان: {}؛ WebSocket: {}؛ مرحله: {}".format(
        state_text, socket_text, phase
    )


def _background_market_service_health(app):
    """Expose the standby collector handoff state without changing service behavior."""
    directory = getattr(app, "user_data_dir", None)
    if not isinstance(directory, str) or not directory:
        return {"state": "not_available", "detail": "user_data_dir_unavailable",
                "app_start_state": "not_available", "app_start_detail": "",
                "heartbeat_age_seconds": None, "status_age_seconds": None,
                "worker_phase": "standby_waiting_for_app", "waiting_for_app": False, "websocket_connected": False,
                "server_only": False, "upstream_connected": False, "ready": False,
                "contiguous_closed_candles": 0, "required_closed_candles": 23,
                "last_success_ms": None, "last_trade_time_ms": None, "last_price": None,
                "received_messages": 0, "valid_market_trades": 0,
                "valid_broadcast_trades": 0, "last_message_received_at_ms": None,
                "last_valid_trade_at_ms": None, "last_valid_broadcast_trade_at_ms": None,
                "closed_candles": 0, "durable_candle_count": 0,
                "connection_attempts": 0, "successful_connections": 0,
                "last_error": "", "last_close_code": None,
                "last_close_reason": "", "last_close_origin": "unknown"}
    status = {}
    try:
        with open(os.path.join(directory, "market-service-status.json"),
                  "r", encoding="utf-8") as stream:
            value = json.load(stream)
        if isinstance(value, dict):
            status = value
    except (OSError, ValueError, TypeError):
        pass
    app_start = {}
    try:
        with open(os.path.join(directory, "market-service-start-status.json"),
                  "r", encoding="utf-8") as stream:
            value = json.load(stream)
        if isinstance(value, dict):
            app_start = value
    except (OSError, ValueError, TypeError):
        pass
    heartbeat_age = None
    try:
        heartbeat_age = max(
            0.0, time.time() - os.path.getmtime(
                os.path.join(directory, "market-app-heartbeat")
            )
        )
    except OSError:
        pass
    waiting_for_app = status.get("state") == "app_process_alive"
    telemetry = {
        "waiting_for_app": waiting_for_app,
        "worker_phase": (
            "standby_waiting_for_app" if waiting_for_app
            else _safe_status(status.get("worker_phase", "unknown"), 80)
        ),
        "websocket_connected": bool(status.get("websocket_connected", False)),
        "server_only": bool(status.get("server_only", False)),
        "upstream_connected": bool(status.get("upstream_connected", False)),
        "ready": bool(status.get("ready", False)),
        "contiguous_closed_candles": int(status.get("contiguous_closed_candles", 0) or 0),
        "required_closed_candles": int(status.get("required_closed_candles", 23) or 23),
        "last_success_ms": status.get("last_success_ms"),
        "last_trade_time_ms": status.get("last_trade_time_ms"),
        "last_price": status.get("last_price"),
        "received_messages": int(status.get("received_messages", 0) or 0),
        "valid_market_trades": int(status.get("valid_market_trades", 0) or 0),
        "valid_broadcast_trades": int(status.get("valid_broadcast_trades", 0) or 0),
        "last_message_received_at_ms": status.get("last_message_received_at_ms"),
        "last_valid_trade_at_ms": status.get("last_valid_trade_at_ms"),
        "last_valid_broadcast_trade_at_ms": status.get("last_valid_broadcast_trade_at_ms"),
        "closed_candles": int(status.get("closed_candles", 0) or 0),
        "durable_candle_count": int(status.get("durable_candle_count", 0) or 0),
        "connection_attempts": int(status.get("connection_attempts", 0) or 0),
        "successful_connections": int(status.get("successful_connections", 0) or 0),
        "last_error": _safe_status(status.get("last_error", ""), 180),
        "last_close_code": status.get("last_close_code"),
        "last_close_reason": _safe_status(status.get("last_close_reason", ""), 180),
        "last_close_origin": _safe_status(status.get("last_close_origin", "unknown"), 48),
    }
    return {
        "state": _safe_status(status.get("state", "not_recorded"), 48),
        "detail": _safe_status(status.get("detail", ""), 180),
        "app_start_state": _safe_status(app_start.get("state", "not_recorded"), 48),
        "app_start_detail": _safe_status(app_start.get("detail", ""), 220),
        "heartbeat_age_seconds": heartbeat_age,
        "status_age_seconds": (
            max(0.0, time.time() - float(status["updated_at_ms"]) / 1000.0)
            if isinstance(status.get("updated_at_ms"), (int, float)) else None
        ),
        **telemetry,
    }


def _read_only_market_data_health(app):
    """Report the independent public-data worker without conflating it with paper execution."""
    worker = getattr(app, "read_only_market_data_worker", None)
    thread = getattr(app, "read_only_market_data_thread", None)
    alive = bool(thread is not None and thread.is_alive())

    # In read-only mode the app deliberately reuses an already-running paper
    # market socket instead of opening a duplicate Tabdeal broadcast connection.
    # Report that as an active shared collector, not WORKER_STOPPED merely
    # because the independent collector thread was never created.
    paper_thread = getattr(app, "auto_trader_thread", None)
    shared_stream = bool(
        getattr(app, "read_only_shared_stream_mode", False)
        and paper_thread is not None and paper_thread.is_alive()
    )
    if shared_stream:
        engine_health = _engine_health(app, True)
        per_symbol = engine_health.get("per_symbol_health")
        selected_symbol = str(getattr(app, "current_symbol", "")).upper()
        selected_status = (
            per_symbol.get(selected_symbol)
            if isinstance(per_symbol, dict) else None
        )
        selected_status = selected_status if isinstance(selected_status, dict) else {}
        builder_status = engine_health.get("selected_symbol_builder_status")
        builder_status = builder_status if isinstance(builder_status, dict) else {}
        return {
            "state": (
                "SHARED_STREAM_ACTIVE"
                if engine_health.get("websocket_connected")
                else "SHARED_STREAM_DISCONNECTED"
            ),
            "source": "shared_paper_market_stream",
            "thread_alive": True,
            "websocket_connected": bool(engine_health.get("websocket_connected")),
            "worker_phase": _safe_status(engine_health.get("worker_phase", "unknown"), 80),
            "received_messages": engine_health.get("received_messages", 0),
            "last_message_received_at_ms": engine_health.get("last_message_received_at_ms"),
            # Preserve the physical shared socket's raw-frame telemetry. These
            # values are copied from ReadOnlyMarketDataWorker.status() by the
            # paper consumer; omitting them here made an active shared stream
            # falsely report zero callbacks and no connection history.
            "message_callback_count": engine_health.get("message_callback_count", 0),
            "last_frame_length": engine_health.get("last_frame_length", 0),
            "last_frame_preview": _safe_status(engine_health.get("last_frame_preview", ""), 180),
            "last_frame_parse_result": _safe_status(engine_health.get("last_frame_parse_result", ""), 60),
            "last_subscription_sent_at_ms": engine_health.get("last_subscription_sent_at_ms"),
            "last_subscription_symbols_sent": [
                _safe_status(value, 32)
                for value in engine_health.get("last_subscription_symbols_sent", [])
                if isinstance(value, str)
            ],
            "connection_attempts": engine_health.get("connection_attempts", 0),
            "successful_connections": engine_health.get("successful_connections", 0),
            "last_connected_at_ms": engine_health.get("last_connected_at_ms"),
            "last_disconnect_at_ms": engine_health.get("last_disconnect_at_ms"),
            "last_close_code": engine_health.get("last_close_code"),
            "last_close_reason": _safe_status(engine_health.get("last_close_reason", ""), 160),
            "last_close_origin": engine_health.get("last_close_origin", "unknown"),
            "last_reconnect_delay_seconds": engine_health.get("last_reconnect_delay_seconds"),
            "websocket_ping_received": engine_health.get("websocket_ping_received", 0),
            "websocket_pong_received": engine_health.get("websocket_pong_received", 0),
            "last_ping_received_at_ms": engine_health.get("last_ping_received_at_ms"),
            "last_pong_received_at_ms": engine_health.get("last_pong_received_at_ms"),
            "valid_market_trades": engine_health.get("valid_market_trades", 0),
            "last_valid_trade_at_ms": engine_health.get("last_valid_trade_at_ms"),
            "closed_candles": engine_health.get("retained_closed_candle_count", 0),
            "durable_candle_count": engine_health.get("durable_candle_count", 0),
            "last_error": _safe_status(engine_health.get("last_stream_error", ""), 240),
            "last_socket_error": _safe_status(
                engine_health.get("last_socket_error")
                or engine_health.get("last_stream_error", ""), 240
            ),
            "transport_route": engine_health.get("transport_route", "default_proxy_policy"),
            # This is the shared paper stream, so its TLS diagnostics must come
            # from the same engine health snapshot. Omitting these keys made a
            # live shared worker appear as not_initialized/0 Android roots.
            "tls_trust_source": engine_health.get("tls_trust_source", "not_initialized"),
            "tls_android_system_ca_count": engine_health.get("tls_android_system_ca_count", 0),
            "tls_openssl_default_ca_count": engine_health.get("tls_openssl_default_ca_count", 0),
            "tls_certificate_verification": engine_health.get("tls_certificate_verification", "required"),
            "tls_hostname_verification": engine_health.get("tls_hostname_verification", True),
            "tls_ca_bundle_sha256": engine_health.get("tls_ca_bundle_sha256", ""),
            "tls_ca_cert_count": engine_health.get("tls_ca_cert_count", 0),
            "tls_ca_crl_count": engine_health.get("tls_ca_crl_count", 0),
            "tls_openssl_version": engine_health.get("tls_openssl_version", ""),
            "tls_verify_code": engine_health.get("tls_verify_code"),
            "tls_verify_message": engine_health.get("tls_verify_message", ""),
            "last_close_code": engine_health.get("last_close_code"),
            "last_close_reason": _safe_status(engine_health.get("last_close_reason", ""), 160),
            "last_close_origin": engine_health.get("last_close_origin", "unknown"),
            "last_disconnect_at_ms": engine_health.get("last_disconnect_at_ms"),
            "last_connected_at_ms": engine_health.get("last_connected_at_ms"),
            "last_reconnect_delay_seconds": engine_health.get("last_reconnect_delay_seconds"),
            "connection_attempts": engine_health.get(
                "connection_attempts", engine_health.get("retry_attempt", 0)
            ),
            "successful_connections": engine_health.get(
                "successful_connections", engine_health.get("reconnect_count", 0) + 1
            ),
            "builder_gaps": builder_status.get("gaps", 0),
            "builder_contiguous_closed_candles": engine_health.get("selected_symbol_contiguous_closed_candles", 0),
            "builder_analysis_usable_closed_candles": engine_health.get("selected_symbol_usable_closed_candles", 0),
            "builder_fresh_contiguous_required": engine_health.get("selected_symbol_fresh_contiguous_required", False),
            "builder_discard_next_close": engine_health.get("selected_symbol_discard_next_close", False),
            "builder_forming_adjacent": engine_health.get("selected_symbol_forming_adjacent", False),
            "builder_ready": engine_health.get("selected_symbol_builder_ready", False),
            "builder_ready_blockers": engine_health.get("selected_symbol_ready_blockers", []),
            "builder_reconnect_count": builder_status.get("reconnect_count", engine_health.get("reconnect_count", 0)),
            "builder_history_clear_count": builder_status.get("history_clear_count", engine_health.get("reconnect_history_clear_count", 0)),
            "builder_last_history_clear_reason": builder_status.get("last_history_clear_reason", engine_health.get("reconnect_last_history_clear_reason", "")),
            "builder_last_gap_missing_minutes": builder_status.get("last_gap_missing_minutes", engine_health.get("reconnect_last_gap_missing_minutes")),
            "builder_partial_buckets_discarded": builder_status.get("partial_buckets_discarded", engine_health.get("reconnect_partial_buckets_discarded", 0)),
            "builder_last_reset_reason": builder_status.get("last_reset_reason", engine_health.get("reconnect_last_reset_reason", "")),
            "builder_reconnect_check_pending": builder_status.get("reconnect_check_pending", False),
            "builder_reconnect_warmup_pending": builder_status.get("reconnect_warmup_pending", False),
            "builder_has_forming_candle": builder_status.get("has_forming_candle", False),
            "builder_forming_open_time_ms": builder_status.get("forming_open_time_ms"),
            "builder_last_trade_timestamp_ms": builder_status.get("last_trade_timestamp_ms"),
            "last_finalize_reason": "",
        }

    if worker is None:
        return {
            "state": "NOT_STARTED",
            "thread_alive": alive,
            "websocket_connected": False,
            "worker_phase": "not_started",
            "tls_trust_source": "not_initialized",
            "tls_android_system_ca_count": 0,
            "tls_openssl_default_ca_count": 0,
            "tls_certificate_verification": "required",
            "tls_hostname_verification": True,
            "received_messages": 0,
            "message_callback_count": 0,
            "last_message_received_at_ms": None,
            "last_frame_length": 0,
            "last_frame_preview": "",
            "last_frame_parse_result": "",
            "last_subscription_sent_at_ms": None,
            "last_subscription_symbols_sent": [],
            "websocket_ping_received": 0,
            "websocket_pong_received": 0,
            "last_ping_received_at_ms": None,
            "last_pong_received_at_ms": None,
            "valid_market_trades": 0,
            "last_valid_trade_at_ms": None,
            "closed_candles": 0,
            "durable_candle_count": 0,
            "last_error": "",
            "last_socket_error": "", "last_close_code": None,
            "last_close_reason": "", "last_close_origin": "unknown", "last_disconnect_at_ms": None,
            "last_connected_at_ms": None, "last_reconnect_delay_seconds": None,
            "connection_attempts": 0, "successful_connections": 0,
            "builder_gaps": 0, "builder_reconnect_count": 0,
            "builder_contiguous_closed_candles": 0,
            "builder_analysis_usable_closed_candles": 0,
            "builder_fresh_contiguous_required": False,
            "builder_discard_next_close": False,
            "builder_forming_adjacent": False,
            "builder_ready": False, "builder_ready_blockers": [],
            "builder_history_clear_count": 0,
            "builder_last_history_clear_reason": "",
            "builder_last_gap_missing_minutes": None,
            "builder_partial_buckets_discarded": 0,
            "builder_last_reset_reason": "",
            "builder_reconnect_check_pending": False,
            "builder_reconnect_warmup_pending": False,
            "builder_has_forming_candle": False,
            "builder_forming_open_time_ms": None,
            "builder_last_trade_timestamp_ms": None,
            "last_finalize_reason": "",
        }
    try:
        snapshot = worker.status()
    except Exception as exc:
        snapshot = {"worker_phase": "status_error",
                    "last_error": type(exc).__name__}
    if not isinstance(snapshot, dict):
        snapshot = {}
    if snapshot.get("server_only") is True:
        try:
            builder_status = worker.builder.status()
        except Exception:
            builder_status = {}
        builder_status = builder_status if isinstance(builder_status, dict) else {}
        server_time = snapshot.get("server_time_ms")
        trade_time = snapshot.get("last_trade_time_ms")
        trade_age = (
            max(0.0, (float(server_time) - float(trade_time)) / 1000.0)
            if isinstance(server_time, (int, float))
            and isinstance(trade_time, (int, float)) else None
        )
        upstream = snapshot.get("upstream_connected") is True
        ready = snapshot.get("ready") is True and builder_status.get("ready") is True
        blockers = builder_status.get("ready_blockers", [])
        forming = snapshot.get("forming_candle")
        return {
            "state": (
                "SERVER_CANDLE_FEED_READY" if alive and upstream and ready
                else "SERVER_CANDLE_FEED_WAITING" if alive and upstream
                else "SERVER_CANDLE_FEED_DISCONNECTED" if alive
                else "WORKER_STOPPED"
            ),
            "source": "cloudflare_worker",
            "candle_source": "cloudflare_worker",
            "thread_alive": alive,
            "server_only": True,
            "upstream_connected": upstream,
            "ready": ready,
            "websocket_connected": False,
            "worker_phase": _safe_status(snapshot.get("worker_phase", "unknown"), 80),
            "transport_route": "cloudflare_worker_https",
            "last_error": _safe_status(snapshot.get("last_error", ""), 240),
            "last_socket_error": "",
            "server_last_price": snapshot.get("last_price"),
            "last_price": snapshot.get("last_price"),
            "last_server_trade_time_ms": trade_time,
            "last_valid_trade_at_ms": trade_time,
            "server_last_trade_age_seconds": trade_age,
            "last_success_ms": snapshot.get("last_success_ms"),
            "server_snapshot_http_request_duration_ms": snapshot.get("last_http_request_duration_ms"),
            "server_snapshot_request_timeout_connect_seconds": snapshot.get("request_timeout_connect_seconds"),
            "server_snapshot_request_timeout_read_seconds": snapshot.get("request_timeout_read_seconds"),
            "server_snapshot_request_exception_type": _safe_status(snapshot.get("last_request_exception_type", ""), 80),
            "server_contiguous_closed_candles": snapshot.get("contiguous_closed_candles", 0),
            "server_required_closed_candles": snapshot.get("required_closed_candles", 23),
            "contiguous_closed_candles": snapshot.get("contiguous_closed_candles", 0),
            "required_closed_candles": snapshot.get("required_closed_candles", 23),
            "received_messages": 0,
            "message_callback_count": 0,
            "last_message_received_at_ms": None,
            "last_frame_length": 0,
            "last_frame_preview": "",
            "last_frame_parse_result": "not_applicable_server_http",
            "last_subscription_sent_at_ms": None,
            "last_subscription_symbols_sent": [],
            "websocket_ping_received": 0,
            "websocket_pong_received": 0,
            "last_ping_received_at_ms": None,
            "last_pong_received_at_ms": None,
            "valid_market_trades": 0,
            "closed_candles": builder_status.get("closed_candles", 0),
            "durable_candle_count": 0,
            "connection_attempts": 0,
            "successful_connections": int(upstream),
            "last_close_code": None,
            "last_close_reason": "",
            "last_close_origin": "not_applicable_server_http",
            "last_disconnect_at_ms": None,
            "last_connected_at_ms": None,
            "last_reconnect_delay_seconds": None,
            "builder_contiguous_closed_candles": builder_status.get("contiguous_closed_candles", 0),
            "builder_analysis_usable_closed_candles": builder_status.get(
                "usable_closed_candles", builder_status.get("contiguous_closed_candles", 0)
            ),
            "builder_fresh_contiguous_required": False,
            "builder_discard_next_close": False,
            "builder_forming_adjacent": builder_status.get("forming_adjacent", False),
            "builder_ready": ready,
            "builder_ready_blockers": [
                _safe_status(item, 64) for item in blockers[:8]
            ] if isinstance(blockers, (list, tuple)) else [],
            "builder_gaps": 0,
            "builder_reconnect_count": 0,
            "builder_history_clear_count": 0,
            "builder_last_gap_missing_minutes": None,
            "builder_last_history_clear_reason": "",
            "builder_last_gap_missing_minutes": None,
            "builder_partial_buckets_discarded": 0,
            "builder_last_reset_reason": "server_snapshot",
            "builder_reconnect_check_pending": False,
            "builder_reconnect_warmup_pending": False,
            "builder_has_forming_candle": isinstance(forming, dict),
            "builder_forming_open_time_ms": (
                forming.get("open_time_ms") if isinstance(forming, dict) else None
            ),
            "builder_last_trade_timestamp_ms": trade_time,
            "last_finalize_reason": "server_snapshot",
        }
    connected = bool(snapshot.get("websocket_connected"))
    phase = _safe_status(snapshot.get("worker_phase", "unknown"), 80)
    if not alive:
        state = "WORKER_STOPPED"
    elif connected:
        state = "CONNECTED"
    else:
        state = "CONNECTING_OR_DISCONNECTED"
    result = {
        "state": state,
        "thread_alive": alive,
        "websocket_connected": connected,
        "worker_phase": phase,
        "transport_route": _safe_status(snapshot.get("transport_route", "default_proxy_policy"), 48),
        "tls_trust_source": _safe_status(snapshot.get("tls_trust_source", "not_initialized"), 80),
        "tls_android_system_ca_count": snapshot.get("tls_android_system_ca_count", 0),
        "tls_openssl_default_ca_count": snapshot.get("tls_openssl_default_ca_count", 0),
        "tls_certificate_verification": _safe_status(snapshot.get("tls_certificate_verification", "required"), 32),
        "tls_hostname_verification": bool(snapshot.get("tls_hostname_verification", True)),
        "tls_ca_bundle_sha256": _safe_status(snapshot.get("tls_ca_bundle_sha256", ""), 64),
        "tls_ca_cert_count": snapshot.get("tls_ca_cert_count", 0),
        "tls_ca_crl_count": snapshot.get("tls_ca_crl_count", 0),
        "tls_openssl_version": _safe_status(snapshot.get("tls_openssl_version", ""), 100),
        "tls_verify_code": snapshot.get("tls_verify_code"),
        "tls_verify_message": _safe_status(snapshot.get("tls_verify_message", ""), 180),
        "received_messages": snapshot.get("received_messages", 0),
        "message_callback_count": snapshot.get("message_callback_count", 0),
        "last_message_received_at_ms": snapshot.get("last_message_received_at_ms"),
        "last_frame_length": snapshot.get("last_frame_length", 0),
        "last_frame_preview": _safe_status(snapshot.get("last_frame_preview", ""), 180),
        "last_frame_parse_result": _safe_status(snapshot.get("last_frame_parse_result", ""), 60),
        "last_subscription_sent_at_ms": snapshot.get("last_subscription_sent_at_ms"),
        "last_subscription_symbols_sent": [
            _safe_status(value, 32) for value in snapshot.get("last_subscription_symbols_sent", [])
            if isinstance(value, str)
        ],
        "websocket_ping_received": snapshot.get("websocket_ping_received", 0),
        "websocket_pong_received": snapshot.get("websocket_pong_received", 0),
        "last_ping_received_at_ms": snapshot.get("last_ping_received_at_ms"),
        "last_pong_received_at_ms": snapshot.get("last_pong_received_at_ms"),
        "valid_market_trades": snapshot.get("valid_market_trades", 0),
        "last_valid_trade_at_ms": snapshot.get("last_valid_trade_at_ms"),
        "closed_candles": snapshot.get("closed_candles", 0),
        "durable_candle_count": snapshot.get("durable_candle_count", 0),
        "last_error": _safe_status(snapshot.get("last_error", ""), 240),
        "last_socket_error": _safe_status(snapshot.get("last_socket_error", ""), 240),
        "last_close_code": snapshot.get("last_close_code"),
        "last_close_reason": _safe_status(snapshot.get("last_close_reason", ""), 160),
        "last_close_origin": snapshot.get("last_close_origin", "unknown"),
        "last_disconnect_at_ms": snapshot.get("last_disconnect_at_ms"),
        "last_connected_at_ms": snapshot.get("last_connected_at_ms"),
        "last_reconnect_delay_seconds": snapshot.get("last_reconnect_delay_seconds"),
        "connection_attempts": snapshot.get("connection_attempts", 0),
        "successful_connections": snapshot.get("successful_connections", 0),
    }
    for key in (
        "builder_gaps", "builder_reconnect_count",
        "builder_contiguous_closed_candles", "builder_analysis_usable_closed_candles",
        "builder_fresh_contiguous_required", "builder_discard_next_close",
        "builder_forming_adjacent", "builder_ready", "builder_ready_blockers",
        "builder_history_clear_count", "builder_last_history_clear_reason",
        "builder_last_gap_missing_minutes", "builder_partial_buckets_discarded",
        "builder_last_reset_reason", "builder_reconnect_check_pending",
        "builder_reconnect_warmup_pending", "builder_has_forming_candle",
        "builder_forming_open_time_ms", "builder_last_trade_timestamp_ms",
        "last_finalize_reason",
    ):
        result[key] = snapshot.get(
            key, "" if "reason" in key else
            None if key == "builder_last_gap_missing_minutes" else
            [] if key == "builder_ready_blockers" else
            False if key in ("builder_fresh_contiguous_required", "builder_discard_next_close",
                             "builder_forming_adjacent", "builder_ready") else 0
        )
    for key in ("received_messages", "websocket_ping_received", "websocket_pong_received",
                "valid_market_trades", "closed_candles", "durable_candle_count",
                "builder_gaps", "builder_reconnect_count",
                "builder_contiguous_closed_candles", "builder_analysis_usable_closed_candles",
                "builder_history_clear_count", "builder_partial_buckets_discarded"):
        value = result[key]
        result[key] = value if type(value) is int and value >= 0 else 0
    blockers = result.get("builder_ready_blockers", [])
    result["builder_ready_blockers"] = (
        [_safe_status(item, 64) for item in blockers[:8]]
        if isinstance(blockers, (list, tuple)) else []
    )
    for key in ("builder_fresh_contiguous_required", "builder_discard_next_close",
                "builder_forming_adjacent", "builder_ready"):
        result[key] = result.get(key) if type(result.get(key)) is bool else False

    # The worker may delegate candle construction to the paper coordinator.
    # In that case retain this worker's socket telemetry but report the
    # coordinator's selected-symbol builder as the authoritative analysis gate.
    paper_thread = getattr(app, "auto_trader_thread", None)
    paper_alive = bool(paper_thread is not None and paper_thread.is_alive())
    if result.get("last_finalize_reason") == "external_consumer_owns_builder" and paper_alive:
        engine_health = _engine_health(app, True)
        selected_builder = engine_health.get("selected_symbol_builder_status")
        selected_builder = selected_builder if isinstance(selected_builder, dict) else {}
        result["candle_source"] = "paper_coordinator_shared_builder"
        result["closed_candles"] = engine_health.get(
            "retained_closed_candle_count", engine_health.get("candle_count", result["closed_candles"])
        )
        result["durable_candle_count"] = engine_health.get(
            "durable_candle_count", result["durable_candle_count"]
        )
        result["builder_contiguous_closed_candles"] = engine_health.get(
            "selected_symbol_contiguous_closed_candles", 0
        )
        result["builder_analysis_usable_closed_candles"] = engine_health.get(
            "selected_symbol_usable_closed_candles", 0
        )
        result["builder_ready"] = engine_health.get("selected_symbol_builder_ready") is True
        result["builder_ready_blockers"] = engine_health.get("selected_symbol_ready_blockers", [])
        result["builder_fresh_contiguous_required"] = (
            engine_health.get("selected_symbol_fresh_contiguous_required") is True
        )
        result["builder_discard_next_close"] = (
            engine_health.get("selected_symbol_discard_next_close") is True
        )
        result["builder_forming_adjacent"] = (
            engine_health.get("selected_symbol_forming_adjacent") is True
        )
        result["builder_gaps"] = selected_builder.get("gaps", result["builder_gaps"])
        result["builder_reconnect_count"] = selected_builder.get(
            "reconnect_count", engine_health.get("reconnect_count", result["builder_reconnect_count"])
        )
        result["builder_history_clear_count"] = selected_builder.get(
            "history_clear_count", engine_health.get("reconnect_history_clear_count", result["builder_history_clear_count"])
        )
        result["builder_last_history_clear_reason"] = selected_builder.get(
            "last_history_clear_reason", engine_health.get("reconnect_last_history_clear_reason", "")
        )
        result["builder_last_gap_missing_minutes"] = selected_builder.get(
            "last_gap_missing_minutes", engine_health.get("reconnect_last_gap_missing_minutes")
        )
        result["builder_partial_buckets_discarded"] = selected_builder.get(
            "partial_buckets_discarded", engine_health.get("reconnect_partial_buckets_discarded", 0)
        )
        result["builder_last_reset_reason"] = selected_builder.get(
            "last_reset_reason", engine_health.get("reconnect_last_reset_reason", "")
        )
        result["builder_reconnect_check_pending"] = selected_builder.get("reconnect_check_pending", False)
        result["builder_reconnect_warmup_pending"] = selected_builder.get("reconnect_warmup_pending", False)
        result["builder_has_forming_candle"] = selected_builder.get("has_forming_candle", False)
        result["builder_forming_open_time_ms"] = selected_builder.get("forming_open_time_ms")
        result["builder_last_trade_timestamp_ms"] = selected_builder.get("last_trade_timestamp_ms")
    else:
        result["candle_source"] = "read_only_worker_builder"
    return result


def build_ai_diagnostic_context(app):
    """Build a read-only snapshot; never include account data, API keys or secrets."""
    diagnostics = _bounded_mapping(
        getattr(app, "last_diagnostic_results", {}),
        APP_DIAGNOSTIC_KEYS,
    )
    market = _bounded_mapping(
        getattr(app, "last_market_snapshot", {}),
        MARKET_KEYS,
    )
    technical = _bounded_mapping(
        getattr(app, "latest_technical_analysis", {}),
        TECHNICAL_KEYS,
    )

    worker_thread = getattr(app, "auto_trader_thread", None)
    worker_alive = bool(worker_thread and worker_thread.is_alive())
    runtime_ready = bool(getattr(app, "runtime_lock_ready", False))
    bids = diagnostics.get("bids", [])
    asks = diagnostics.get("asks", [])
    book_status = "parsed" if bids and asks else "not_available"

    return {
        "app_version": APP_VERSION,
        "selected_symbol": _safe_status(getattr(app, "current_symbol", "unknown"), 40),
        "diagnostics": diagnostics,
        "order_book": {
            "status": book_status,
            "bid_levels": len(bids) if isinstance(bids, list) else 0,
            "ask_levels": len(asks) if isinstance(asks, list) else 0,
            "bids": _safe_value(bids),
            "asks": _safe_value(asks),
        },
        "diagnostic_time": _safe_status(
            getattr(app, "last_diagnostic_time", "unknown"), 80
        ),
        "market_snapshot": market,
        "technical_analysis": technical,
        "read_only_market_data": _read_only_market_data_health(app),
        "engine": {
            "thread_alive": worker_alive,
            "worker_status": _safe_status(
                getattr(app, "auto_worker_status", "not_reported")
            ),
            "worker_status_time": _safe_status(
                getattr(app, "auto_worker_status_time", ""), 80
            ),
            "health": _engine_health(app, worker_alive),
            "runtime_guard_ready": runtime_ready,
            "runtime_guard_error": _safe_status(
                getattr(app, "runtime_lock_error", "")
            ),
            "coordinator_session_ready": bool(
                getattr(app, "coordinator_session", None)
            ),
            "coordinator_session_error": _safe_status(
                getattr(app, "coordinator_session_error", "")
            ),
        },
        "interface": {
            "persian_font_loaded": bool(getattr(app, "ai_font_loaded", False)),
            "font_load_error": _safe_status(getattr(app, "ai_font_error", "")),
        },
        "access_mode": "read_only",
        "data_scope": (
            "Only the current in-memory diagnostic snapshot, public market/order-book "
            "data, engine health flags and interface status are supplied. "
            "No source files, private app storage, account data, balances, positions, "
            "API credentials or secrets are read or transmitted."
        ),
        "restrictions": [
            "no settings changes", "no trading", "no order placement",
            "no order cancellation", "no account or credential access",
            "no file-system browsing",
        ],
    }


def build_engine_health_report_lines(app):
    """Return bounded, privacy-safe engine telemetry for the on-device report."""
    health = build_ai_diagnostic_context(app)["engine"]["health"]

    def value(key, default="not recorded"):
        item = health.get(key)
        return default if item is None or item == "" else str(item)

    def age(key):
        item = health.get(key)
        return "not recorded" if item is None else "{:.1f}".format(float(item))

    lines = [
        "سلامت جریان معاملات: " + value("health_state", "UNKNOWN"),
        "مرحله کاری موتور: " + value("worker_phase"),
        "منبع کندل موتور: " + (
            "فقط سرور Cloudflare" if health.get("server_only") is True
            else value("candle_source", "not recorded")
        ),
        "اتصال upstream سرور: " + value("upstream_connected", "false"),
        "تازگی Snapshot سرور: age={}ms؛ تازه={}؛ آماده={}؛ upstream={}؛ مدت دریافت={}ms".format(
            value("server_snapshot_age_ms"), value("server_snapshot_recent", "false"),
            value("server_snapshot_ready", "false"),
            value("server_snapshot_upstream_connected", "false"),
            value("server_snapshot_poll_duration_ms"),
        ),
        "درخواست HTTPS کندل سرور: زمان پاسخ={}ms؛ timeout اتصال={}s؛ timeout خواندن={}s؛ نوع خطا={}".format(
            value("server_snapshot_http_request_duration_ms"),
            value("server_snapshot_request_timeout_connect_seconds"),
            value("server_snapshot_request_timeout_read_seconds"),
            value("server_snapshot_request_exception_type", "none"),
        ),
        "آخرین زمان موفقیت Snapshot سرور (ms): " + value("server_snapshot_success_ms"),
        "آمادگی داده سرور: " + value("ready", "false"),
        "استفاده از fallback محلی: " + value("local_candle_fallback", "false"),
        "WebSocket گوشی برای کندل: " + (
            "غیرفعال" if health.get("android_websocket_disabled") is True
            else value("websocket_connected", "false")
        ),
        "آخرین قیمت سرور: " + value("server_last_price"),
        "عمر آخرین معامله سرور (ثانیه): " + age("server_last_trade_age_seconds"),
        "مسیر اتصال WebSocket: " + value("transport_route", "default_proxy_policy"),
        "اتصال WebSocket: " + value("websocket_connected", "false"),
        "منبع اعتماد TLS موتور: " + value("tls_trust_source", "not_initialized"),
        "گواهی‌های ریشه اندروید TLS موتور: " + value("tls_android_system_ca_count", "0"),
        "گواهی‌های مخزن پیش‌فرض OpenSSL: " + value("tls_openssl_default_ca_count", "0"),
        "اعتبارسنجی گواهی/نام میزبان TLS موتور: " + value("tls_certificate_verification", "required") + "/" + value("tls_hostname_verification", "true"),
        "تعداد گواهی‌های CA بارگذاری‌شده: " + value("tls_ca_cert_count", "0"),
        "اثر انگشت مخزن CA: " + value("tls_ca_bundle_sha256", "ثبت نشده"),
        "نسخه OpenSSL: " + value("tls_openssl_version", "ثبت نشده"),
        "کد اعتبارسنجی TLS: " + value("tls_verify_code", "ثبت نشده"),
        "شرح اعتبارسنجی TLS: " + value("tls_verify_message", "ثبت نشده"),
        "رشته معامله‌گر زنده: " + value("thread_alive", "false"),
        "تلاش اتصال مجدد متوالی: " + value("retry_attempt", "0"),
        "اتصال‌های مجدد در این اجرا: " + value("reconnect_count", "0"),
        "پیام‌های دریافتی: " + value("received_messages", "0"),
        "پیام‌های کنترلی/غیرمعاملاتی: " + value("control_messages", "0"),
        "معاملات معتبر همه نمادها: " + value("valid_market_trades", "0"),
        "معاملات معتبر نماد انتخابی: " + value("selected_symbol_trade_count", "0"),
        "عمر آخرین معامله نماد انتخابی (ثانیه): " + age("selected_symbol_trade_age_seconds"),
        "کندل‌های پیوسته برای تحلیل: " + value("candle_count", "0"),
        "کندل‌های بستهٔ نگهداری‌شده در حافظه: " + value("retained_closed_candle_count", value("candle_count", "0")),
        "کل کندل‌های ذخیره‌شده دائمی: " + value("durable_candle_count", "0"),
        "حذف کندل ناقص پس از اتصال مجدد: " + value("reconnect_partial_buckets_discarded", "0"),
        "پاک‌سازی تاریخچه کندل: " + value("reconnect_history_clear_count", "0"),
        "آخرین علت بازنشانی کندل: " + value("reconnect_last_reset_reason"),
        "دقایق ازدست‌رفته در آخرین شکاف موتور اصلی: " + value("reconnect_last_gap_missing_minutes", "ثبت‌نشده"),
        "علت واقعی آخرین پاک‌سازی موتور اصلی: " + value("reconnect_last_history_clear_reason", "ثبت‌نشده"),
        "رد به‌علت sequence تکراری: " + value("duplicate_sequence_rejections", "0"),
        "رد به‌علت sequence قدیمی: " + value("older_sequence_rejections", "0"),
        "رد به‌علت ترتیب زمانی: " + value("out_of_order_rejections", "0"),
        (
            "کندل‌های باقی‌مانده تا تحلیل: " + str(max(
                0, int(health.get("analysis_required_candles", 23) or 23)
                - int(health.get(
                    "selected_symbol_contiguous_closed_candles",
                    health.get("candle_count", 0),
                ) or 0)
            ))
            if health.get("thread_alive")
            and health.get("health_state") not in ("BLOCKED_BY_SAFETY", "WORKER_STOPPED")
            else (
                "کندل‌های باقی‌مانده تا تحلیل: در دسترس نیست؛ موتور اصلی زنده نیست "
                "(آخرین شمارش ثبت‌شده: {} کندل بسته).".format(
                    int(health.get("candle_count", 0) or 0)
                )
            )
        ),
        "بازه هر کندل (ثانیه): " + value("candle_interval_seconds", "60"),
        "پیشرفت کندل‌های یک‌دقیقه‌ای نماد انتخابی: " + value("timeframe_history_progress", "در انتظار داده"),
        "آمادگی واقعی کندل‌ساز نماد انتخابی: ready={}, blockers={}".format(
            value("selected_symbol_builder_ready", value("builder_ready", "false")),
            value("selected_symbol_builder_blockers", "ثبت نشده"),
        ),
        "پیشرفت کندل‌های یک‌دقیقه‌ای به تفکیک نماد: " + value("per_symbol_candle_progress", "ثبت نشده"),
        "علت دقیق آماده‌نبودن کندل‌ساز هر نماد: " + value("per_symbol_readiness", "ثبت نشده"),
        "نماد موقعیت بازیابی‌شده: " + value("recovered_position_symbol", "ندارد"),
        "سن آخرین ذخیرهٔ موقعیت بازیابی‌شده (ثانیه): " + age("persisted_position_checkpoint_age_seconds"),
        "نیاز به بستن موقعیت هنگام بازیابی: " + value("persisted_position_recovery_requires_flatten", "ثبت نشده"),
        "وضعیت بازیابی کندل‌های ازدست‌رفته: " + (
            "تاریخچه فقط از سرور دریافت می‌شود؛ هنگام قطع یا نامعتبر بودن سرور، تحلیل و ورود متوقف می‌شود و fallback محلی وجود ندارد."
            if health.get("server_only") is True else
            "مسیر عمومی معتبر تاریخچه هنوز تأیید نشده؛ کندل ساختگی تولید نمی‌شود."
        ),
        "تأیید نماد موقعیت در فهرست صرافی: " + value("recovered_position_symbol_verified", "ثبت نشده"),
        "علت انتخاب/رد اشتراک نماد موقعیت: " + value("subscription_selection_reason", "ثبت نشده"),
        "نمادهای تحت پایش موتور: " + (
            "، ".join(health.get("subscribed_symbols", []))
            if isinstance(health.get("subscribed_symbols"), list) and health.get("subscribed_symbols")
            else "ثبت نشده"
        ),
        "نمادهای دارای تصویر تحلیلی تازه: " + (
            "، ".join(health.get("candidate_symbols", []))
            if isinstance(health.get("candidate_symbols"), list) and health.get("candidate_symbols")
            else "هنوز ثبت نشده"
        ),
        "شرط ورود آزمایشی: ۲۳ کندل بسته و پیوستهٔ ۱m و سیگنال معتبر ۱m؛ ۵m/۱۵m شرط ورود نیستند",
        "آماده‌بودن کندل‌ساز: " + value("builder_ready", "false"),
        "عمر آخرین اسکن موتور (ثانیه): " + (
            age("last_scan_age_seconds")
            if health.get("last_scan_age_seconds") is not None
            else (
                "هنوز اجرا نشده؛ در انتظار تکمیل کندل‌های معتبر"
                if health.get("health_state") == "WARMING_UP"
                else (
                    "کندل‌ساز آماده است؛ در انتظار نخستین تصویر تحلیلی و اسکن"
                    if health.get("health_state") == "WAITING_FOR_FIRST_SCAN"
                    else "اسکن هنوز ثبت نشده یا دادهٔ زمان‌بندی در دسترس نیست"
                )
            )
        ),
        ("عمر اتصال Worker (ثانیه): " if health.get("server_only") is True
         else "عمر اتصال WebSocket (ثانیه): ") + age("connected_age_seconds"),
        "آخرین خطای جریان: " + value("last_stream_error", "ندارد")[:240],
        "آخرین سیگنال تحلیلی ۱m: " + value("last_entry_signal", "هنوز ثبت نشده"),
        "SMA10 / SMA20: {}/{}".format(value("last_entry_sma10"), value("last_entry_sma20")),
        "RSI14 / ATR14: {}/{}".format(value("last_entry_rsi14"), value("last_entry_atr14")),
        "ناحیه ورود: نوع={}؛ تأیید={}؛ برگشت={}".format(
            value("last_entry_zone_type"), value("last_entry_zone_confirmed"),
            value("last_entry_zone_rejection"),
        ),
        "دلیل فنی پذیرش/رد سیگنال: " + value("last_entry_eligibility_reason", "هنوز اسکن نشده")[:240],
        "نامزدهای معتبر پس از فیلتر استراتژی: " + value("last_entry_candidate_count", "ثبت نشده"),
        "نتیجه کنترل موتور/ریسک برای آخرین اسکن: " + value("last_entry_risk_state", "هنوز ثبت نشده")[:240],
        "وضعیت کنترل موتور/ریسک: halted={}؛ reason={}؛ entries_paused={}؛ open_position={}".format(
            value("last_entry_engine_halted"), value("last_entry_halt_reason", "ندارد"),
            value("last_entry_entries_paused"), value("last_entry_open_position"),
        ),
        "وجه نقد مجازی / سقف زیان معامله / سقف زیان روزانه (USDT): {}/{}/{}".format(
            value("last_entry_cash"), value("last_entry_max_trade_loss_usdt"),
            value("last_entry_daily_loss_limit_usdt"),
        ),
    ]
    # This collector is deliberately independent of the paper engine and its
    # emergency/risk gates; expose its own transport and ingestion evidence.
    data = _read_only_market_data_health(app)
    standby = _background_market_service_health(app)
    lines.extend([
        "وضعیت سرویس جمع‌آوری پس‌زمینه: " + (
            "آماده‌باش؛ برنامه اصلی فعال است و سرویس تا خروج برنامه دریافت را شروع نمی‌کند"
            if standby.get("waiting_for_app") else standby["state"]
        ),
        "جزئیات سرویس جمع‌آوری پس‌زمینه: " + (standby["detail"] or "ثبت نشده"),
        "مرحله واقعی کارگر سرویس: " + (
            "آماده‌باش؛ کارگر مستقل هنوز فعال نشده"
            if standby.get("waiting_for_app") else standby["worker_phase"]
        ),
        "اتصال upstream سرویس: " + (
            "در حالت آماده‌باش برقرار نمی‌شود"
            if standby.get("waiting_for_app") else str(standby["upstream_connected"])
        ),
        "آمادگی تاریخچه سرور سرویس: " + (
            "پس از تحویل کار به سرویس بررسی می‌شود"
            if standby.get("waiting_for_app") else str(standby["ready"])
        ),
        "کندل‌های پیوسته سرویس: " + (
            "در حالت آماده‌باش جمع‌آوری نمی‌شود"
            if standby.get("waiting_for_app") else "{}/{}".format(
                standby["contiguous_closed_candles"], standby["required_closed_candles"]
            )
        ),
        "پیام‌های دریافتی سرویس: " + (
            "در حالت آماده‌باش دریافت ندارد"
            if standby.get("waiting_for_app") else str(standby["received_messages"])
        ),
        "معاملات معتبر دریافت‌شده توسط سرویس: " + (
            "در حالت آماده‌باش دریافت ندارد"
            if standby.get("waiting_for_app") else str(standby["valid_market_trades"])
        ),
        "کندل‌های بسته‌شده سرویس: " + (
            "در حالت آماده‌باش جمع‌آوری نمی‌شود"
            if standby.get("waiting_for_app") else str(standby["closed_candles"])
        ),
        "کندل‌های ذخیره‌شده سرویس: " + (
            "در حالت آماده‌باش جمع‌آوری نمی‌شود"
            if standby.get("waiting_for_app") else str(standby["durable_candle_count"])
        ),
        "آخرین خطای سرویس: " + (standby["last_error"] or "ندارد"),
        "نتیجه درخواست شروع سرویس از برنامه: " + standby["app_start_state"],
        "جزئیات درخواست شروع سرویس: " + (standby["app_start_detail"] or "ثبت نشده"),
        "عمر آخرین ضربان برنامه (ثانیه): " + (
            "{:.1f}".format(standby["heartbeat_age_seconds"])
            if standby["heartbeat_age_seconds"] is not None else "ثبت نشده"
        ),
        "عمر آخرین وضعیت سرویس (ثانیه): " + (
            "{:.1f}".format(standby["status_age_seconds"])
            if standby["status_age_seconds"] is not None else "ثبت نشده"
        ),
        "وضعیت پایش فقط داده: " + data["state"],
        "مرحله کارگر فقط داده: " + data["worker_phase"],
        "مسیر اتصال کارگر فقط داده: " + data.get("transport_route", "default_proxy_policy"),
        "رشته کارگر فقط داده زنده: " + str(data["thread_alive"]),
        "منبع کارگر فقط داده: " + str(data.get("source", "not_recorded")),
        "اتصال upstream فقط داده: " + str(data.get("upstream_connected", False)),
        "آمادگی سرور فقط داده: " + str(data.get("ready", False)),
        "کندل‌های پیوسته فقط داده: {}/{}".format(
            data.get("builder_contiguous_closed_candles", 0), 23
        ),
        "قیمت سرور فقط داده: " + str(data.get("server_last_price", "ثبت نشده")),
        "WebSocket گوشی فقط داده: " + (
            "غیرفعال" if data.get("server_only") is True
            else str(data["websocket_connected"])
        ),
        "پیام‌های دریافتی کارگر فقط داده: " + str(data["received_messages"]),
        "تعداد ورود به callback پیام خام: " + str(data.get("message_callback_count", 0)),
        "طول آخرین فریم خام: " + str(data.get("last_frame_length", 0)),
        "نمونه آخرین فریم خام: " + (data.get("last_frame_preview", "") or "هنوز پیامی دریافت نشده"),
        "نتیجه پردازش آخرین فریم: " + (data.get("last_frame_parse_result", "") or "ثبت نشده"),
        "زمان ارسال اشتراک نمادها: " + str(data.get("last_subscription_sent_at_ms") if data.get("last_subscription_sent_at_ms") is not None else "ثبت نشده"),
        "نمادهای ارسال‌شده برای اشتراک: " + (",".join(data.get("last_subscription_symbols_sent", [])) or "ثبت نشده"),
        "Ping دریافتی از سرور: " + str(data["websocket_ping_received"]),
        "Pong دریافتی از سرور: " + str(data["websocket_pong_received"]),
        "زمان آخرین پیام دریافتی (میلی‌ثانیه): " + str(data["last_message_received_at_ms"] if data["last_message_received_at_ms"] is not None else "ثبت نشده"),
        "زمان آخرین Pong (میلی‌ثانیه): " + str(data["last_pong_received_at_ms"] if data["last_pong_received_at_ms"] is not None else "ثبت نشده"),
        "زمان آخرین معامله معتبر (میلی‌ثانیه): " + str(data["last_valid_trade_at_ms"] if data["last_valid_trade_at_ms"] is not None else "ثبت نشده"),
        "معاملات معتبر کارگر فقط داده: " + str(data["valid_market_trades"]),
        "کندل‌های بسته کارگر فقط داده: " + str(data["closed_candles"]),
        "کندل‌های پیوسته کارگر فقط داده: " + str(data["builder_contiguous_closed_candles"]),
        "کندل‌های معتبر برای تحلیل پس از شکاف فقط داده: {}/۲۳".format(
            data["builder_analysis_usable_closed_candles"]
        ),
        "الزام به استفاده از تاریخچه پیوسته تازه پس از شکاف: " + str(data["builder_fresh_contiguous_required"]),
        "وضعیت تکمیل تاریخچه تازه پس از شکاف: " + (
            "تکمیل شده" if (
                data["builder_fresh_contiguous_required"]
                and data["builder_ready"]
                and data["builder_analysis_usable_closed_candles"] >= 23
            ) else (
                "در حال تکمیل" if data["builder_fresh_contiguous_required"]
                else "الزام فعال نیست"
            )
        ),
        "آمادگی کندل‌ساز فقط داده: " + str(data["builder_ready"]),
        "مانع آمادگی کندل‌ساز فقط داده: " + (
            ",".join(data["builder_ready_blockers"])
            if data["builder_ready_blockers"] else "ثبت نشده"
        ),
        "اتصال کندل در حال تشکیل به تاریخچه فقط داده: " + str(data["builder_forming_adjacent"]),
        "کندل‌های ذخیره‌شده کارگر فقط داده: " + str(data["durable_candle_count"]),
        "شکاف‌های کندل‌ساز کارگر: " + str(data["builder_gaps"]),
        "اتصال مجدد کارگر: " + str(data["builder_reconnect_count"]),
        "دفعات پاک‌سازی تاریخچه کارگر: " + str(data["builder_history_clear_count"]),
        "آخرین علت واقعی پاک‌سازی تاریخچه کارگر: " + str(data["builder_last_history_clear_reason"] or "هنوز ثبت نشده"),
        "دقایق ازدست‌رفته در آخرین شکاف: " + str(data["builder_last_gap_missing_minutes"] if data["builder_last_gap_missing_minutes"] is not None else "ثبت نشده"),
        "کندل ناقص حذف‌شده کارگر: " + str(data["builder_partial_buckets_discarded"]),
        "آخرین علت بازنشانی کندل‌ساز کارگر: " + str(data["builder_last_reset_reason"] or "ثبت نشده"),
        "بررسی پیوستگی پس از اتصال مجدد: " + str(data["builder_reconnect_check_pending"]),
        "انتظار کندل کامل پس از اتصال مجدد: " + str(data["builder_reconnect_warmup_pending"]),
        "وضعیت کندل در حال تشکیل کارگر: " + str(data["builder_has_forming_candle"]),
        "آخرین علت نهایی‌سازی کندل: " + str(data["last_finalize_reason"] or "ثبت نشده"),
        "تعداد تلاش‌های اتصال کارگر: " + str(data["connection_attempts"]),
        "اتصال‌های موفق کارگر: " + str(data["successful_connections"]),
        "آخرین کد بسته‌شدن WebSocket: " + str(data["last_close_code"] if data["last_close_code"] is not None else "ثبت نشده"),
        "علت آخرین بسته‌شدن WebSocket: " + (data["last_close_reason"] or "ثبت نشده"),
        "مبدأ بسته‌شدن WebSocket: " + str(data.get("last_close_origin", "unknown")),
        "آخرین خطای سوکت: " + (data["last_socket_error"] or "ندارد"),
        "زمان آخرین قطع اتصال (میلی‌ثانیه): " + str(data["last_disconnect_at_ms"] if data["last_disconnect_at_ms"] is not None else "ثبت نشده"),
        "زمان آخرین اتصال موفق (میلی‌ثانیه): " + str(data["last_connected_at_ms"] if data["last_connected_at_ms"] is not None else "ثبت نشده"),
        "تأخیر آخرین تلاش اتصال مجدد (ثانیه): " + str(data["last_reconnect_delay_seconds"] if data["last_reconnect_delay_seconds"] is not None else "ثبت نشده"),
        "منبع اعتماد TLS کارگر فقط داده: " + data.get("tls_trust_source", "not_initialized"),
        "گواهی‌های ریشه اندروید در TLS: " + str(data.get("tls_android_system_ca_count", 0)),
        "گواهی‌های مخزن پیش‌فرض OpenSSL: " + str(data.get("tls_openssl_default_ca_count", 0)),
        "اعتبارسنجی گواهی/نام میزبان TLS: " + data.get("tls_certificate_verification", "required") + "/" + str(data.get("tls_hostname_verification", True)),
        "تعداد CA در مخزن TLS: " + str(data.get("tls_ca_cert_count", 0)),
        "اثر انگشت مخزن CA: " + (data.get("tls_ca_bundle_sha256") or "ثبت نشده"),
        "نسخه OpenSSL: " + (data.get("tls_openssl_version") or "ثبت نشده"),
        "کد خطای اعتبارسنجی TLS: " + str(data.get("tls_verify_code") if data.get("tls_verify_code") is not None else "ثبت نشده"),
        "شرح خطای اعتبارسنجی TLS: " + (data.get("tls_verify_message") or "ثبت نشده"),
        "آخرین خطای کارگر فقط داده: " + (data["last_error"] or "ندارد"),
    ])

    # Read-only exit audit of recent paper trades; this does not mutate engine state.
    engine = getattr(app, "auto_engine", None)
    closed_trades = getattr(engine, "closed_trades", None)
    if isinstance(closed_trades, list) and closed_trades:
        summary = summarize_closed_trades(closed_trades, limit=20)
        holding = summary.get("holding_time", {})
        average_seconds = holding.get("average_seconds")
        average_text = (
            "{:.1f} ثانیه".format(average_seconds)
            if isinstance(average_seconds, (int, float))
            and not isinstance(average_seconds, bool)
            else "دادهٔ زمان نگهداری ثبت نشده"
        )
        reasons = summary.get("reasons", {})
        reason_text = "، ".join(
            "{}={}".format(str(reason)[:32], count)
            for reason, count in sorted(reasons.items())
        ) or "ثبت نشده"
        exit_sources = summary.get("exit_sources", {})
        exit_source_text = "، ".join(
            "{}={}".format(str(source)[:40], count)
            for source, count in sorted(exit_sources.items())
        ) or "ثبت نشده"
        holding_by_reason = summary.get("holding_time_by_reason", {})
        holding_reason_text = "، ".join(
            "{}: {} معامله، میانگین {} ثانیه".format(
                str(reason)[:32],
                stats.get("count", 0),
                ("{:.1f}".format(stats["average_seconds"])
                 if isinstance(stats.get("average_seconds"), (int, float))
                 and not isinstance(stats.get("average_seconds"), bool)
                 else "نامشخص"),
            )
            for reason, stats in sorted(holding_by_reason.items())
            if isinstance(stats, dict)
        ) or "ثبت نشده"
        lines.extend([
            "ممیزی آخرین معاملات آزمایشی: {} معامله معتبر از {} بررسی‌شده".format(
                summary.get("valid", 0), summary.get("requested", 0)
            ),
            "نتیجه معاملات: برد={} | باخت={} | سربه‌سر={}".format(
                summary.get("wins", 0), summary.get("losses", 0),
                summary.get("breakeven", 0)
            ),
            "سود/زیان خالص معاملات بررسی‌شده (USDT): {:+.8f}".format(
                summary.get("net_pnl", 0.0)
            ),
            "میانگین زمان نگهداری معامله: " + average_text,
            "علت‌های ثبت‌شده خروج: " + reason_text,
            "منبع فنی خروج معاملات: " + exit_source_text,
            "مدت نگهداری به تفکیک علت خروج: " + holding_reason_text,
            "کارمزد مجموع معاملات بررسی‌شده (USDT): {:.8f}".format(
                summary.get("fees_total", 0.0)
            ),
        ])
    # Strategy qualification is separate from the AI chat assistant and is
    # strictly read-only. Missing safety telemetry is an automatic NOT READY.
    engine = getattr(app, "auto_engine", None)
    if engine is not None:
        trades = getattr(engine, "closed_trades", [])
        audit = dict(getattr(engine, "evaluation_audit", {}) or {})
        audit["open_position"] = getattr(engine, "position", None) is not None
        try:
            evaluation = evaluate_paper_performance(
                trades if isinstance(trades, (list, tuple)) else [],
                initial_capital=getattr(engine, "initial_capital", 8.0),
                audit=audit,
            )
            factor = evaluation.get("profit_factor")
            factor_text = (
                "∞" if factor == float("inf")
                else ("ثبت نشده" if factor is None else "{:.2f}".format(factor))
            )
            risk_text = (
                "تأیید نشده" if evaluation.get("risk_compliance_percent") is None
                else "{:.1f}%".format(evaluation["risk_compliance_percent"])
            )
            lines.extend([
                "ارزیابی عملکرد راهبرد آزمایشی (فقط‌خواندنی): "
                + ("آماده بررسی دستی" if evaluation["ready_for_manual_review"]
                   else "هنوز آماده نیست"),
                "معاملات بسته و ممیزی‌شده: {}/{} حداقل".format(
                    evaluation["closed_trades"], 100
                ),
                "معاملات قدیمی بدون شواهد ممیزی: {}".format(
                    evaluation["legacy_unverified_trades"]
                ),
                "مدت مشاهده بازار: {:.1f}/30 روز".format(evaluation["observed_days"]),
                "سود خالص کل پس از کارمزد (USDT): {:+.8f}".format(evaluation["net_pnl"]),
                "درصد برد: {:.1f}%".format(evaluation["win_rate_percent"]),
                "Profit Factor: " + factor_text,
                "حداکثر افت سرمایه: {:.2f}% (حد مجاز 5%)".format(
                    evaluation["max_drawdown_percent"]
                ),
                "رعایت کنترل ریسک: " + risk_text,
                "بررسی‌های ریسک موفق/کل: {}/{}".format(
                    evaluation.get("risk_checks_passed")
                    if evaluation.get("risk_checks_passed") is not None else "نامشخص",
                    evaluation.get("risk_checks_total")
                    if evaluation.get("risk_checks_total") is not None else "نامشخص",
                ),
                "سفارش تکراری ثبت‌شده: " + (
                    "تأیید نشده" if evaluation["duplicate_orders"] is None
                    else str(int(evaluation["duplicate_orders"]))
                ),
                "موقعیت آزمایشی باز: " + ("بله" if audit["open_position"] else "خیر"),
                "معامله با داده نامعتبر: " + (
                    "تأیید نشده" if evaluation["invalid_data_trades"] is None
                    else str(int(evaluation["invalid_data_trades"]))
                ),
                "مجوز معامله واقعی: خاموش؛ این ارزیابی هیچ مجوزی صادر نمی‌کند",
            ])
        except Exception as exc:
            lines.extend([
                "ارزیابی عملکرد راهبرد آزمایشی: خطا؛ ارزیابی رد شد",
                "جزئیات خطای ارزیابی: {}: {}".format(
                    type(exc).__name__, str(exc)[:160]
                ),
                "مجوز معامله واقعی: خاموش",
            ])
    return lines



def build_orderbook_health_report_lines(app):
    """Report the latest order-book poll outcome, not merely an older valid snapshot."""
    diagnostics = getattr(app, "last_diagnostic_results", {})
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    snapshot = getattr(app, "last_market_snapshot", {})
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    bids = snapshot.get("bids", diagnostics.get("bids", []))
    asks = snapshot.get("asks", diagnostics.get("asks", []))
    bids = bids if isinstance(bids, (list, tuple)) else []
    asks = asks if isinstance(asks, (list, tuple)) else []
    last_error = _safe_status(getattr(app, "orderbook_last_error", ""), 220)
    last_success = _safe_status(
        getattr(app, "orderbook_last_success_at", "")
        or diagnostics.get("orderbook_poll_last_success", ""), 80
    )
    updates = getattr(app, "orderbook_update_count", diagnostics.get("orderbook_poll_updates", 0))
    if type(updates) is not int or updates < 0:
        updates = 0
    if last_error:
        # An initial connection-check book is still a valid prior snapshot.
        # If the first automatic poll fails, report it as stale rather than
        # claiming that no valid order book has ever been received.
        state = (
            "POLL_FAILED_STALE"
            if last_success or (bids and asks)
            else "POLL_FAILED_NO_VALID_SNAPSHOT"
        )
    elif last_success:
        state = "LATEST_POLL_SUCCESS"
    elif bids and asks:
        state = "INITIAL_CHECK_SUCCESS_ONLY"
    else:
        state = "NOT_VERIFIED"
    symbol = _safe_status(
        snapshot.get("symbol") or diagnostics.get("market_symbol")
        or getattr(app, "current_symbol", "unknown"), 40
    )
    return [
        "وضعیت آخرین دریافت دفتر سفارش: " + state,
        "نماد آخرین تصویر دفتر سفارش: " + symbol,
        "ردیف‌های معتبر تصویر ذخیره‌شده: خرید={} | فروش={}".format(len(bids), len(asks)),
        "تعداد دریافت‌های خودکار موفق: " + str(updates),
        "زمان آخرین دریافت خودکار موفق: " + (last_success or "ثبت نشده"),
        "خطای آخرین دریافت خودکار: " + (last_error or "ندارد"),
    ]
