# Cloudflare BTC/USDT Candle Ingest — Safe Implementation Plan

Status: design only. This branch is isolated from the Android release branch.
No deployment, production Worker replacement, exchange credentials, or live trading is performed by this document.

## Goal

Provide a read-only public-market data service for BTC_USDT that can preserve verified one-minute OHLCV candles across client disconnects and reconnects. The Android app must continue to work without this service until an explicit, separately tested integration is released.

## Verified constraints from the Android baseline

- Exchange broadcast endpoint currently used by the read-only probe: `wss://api1.tabdeal.org/special_margin/broadcast/`.
- Broadcast messages are expected to contain a `trade` object.
- A trade must identify its symbol; only `BTC_USDT` is ingested in the first phase.
- Price and quantity must be finite positive numbers.
- Timestamp must parse as epoch seconds/milliseconds or timezone-aware ISO-8601.
- Optional sequence IDs must be nonnegative integers.
- Stale events must not refresh stream liveness or paper marks.
- Do not infer missing fields or fabricate candles.
- The analysis engine requires 23 fully observed contiguous closed one-minute candles.

## Proposed service layout

1. A Worker HTTP router exposes read-only health, latest-candle, and bounded history endpoints.
2. A SQLite-backed Durable Object owns one BTC_USDT stream and its candle archive.
3. The Durable Object connects to the public exchange broadcast and filters BTC_USDT.
4. Outbound WebSocket lifecycle is explicitly rotated and reconnected with exponential backoff and jitter. Do not assume outbound sockets can hibernate.
5. Candle rows are committed transactionally; a reconnect boundary is recorded. Partial reconnect candles are never represented as fully observed.
6. The Android client fetches history and receives a clear continuity/readiness result. It must not trade from stale or incomplete data.

## Required persisted fields

- symbol
- open_time_ms (UTC minute boundary)
- open, high, low, close
- volume
- first_trade_time_ms and last_trade_time_ms
- first_sequence and last_sequence when provided
- completeness/status (complete, partial, invalidated)
- source connection/session identifier

A candle is eligible for analysis only when it is closed, validated, and belongs to the newest contiguous sequence of fully observed candles after the most recent confirmed gap.

## API contract (proposed; not yet implemented)

- `GET /health`: service state, upstream state, last accepted trade time, last error category.
- `GET /v1/markets/BTC_USDT/candles?interval=1m&limit=N`: newest validated candles, newest first or explicitly documented ordering.
- `GET /v1/markets/BTC_USDT/readiness`: contiguous closed-candle count, required count (23), gap boundary, ready boolean.
- No endpoint accepts exchange API keys, order instructions, leverage, or trading permissions.

## Safety and correctness gates

- Reject malformed, oversized, stale, future-skewed, wrong-symbol, duplicate, and out-of-order events.
- Preserve verified historical rows; never silently bridge a missing minute.
- Use UTC minute boundaries consistently.
- Make writes idempotent where a stable sequence identifier exists.
- Record when sequence identifiers are absent; do not pretend timestamp-only deduplication is perfect.
- Enforce request limits and bounded history responses.
- Keep diagnostics read-only and avoid exposing secrets or raw sensitive payloads.

## Required tests before deployment

1. Valid trade parsing and symbol filtering.
2. Duplicate sequence and delayed same-minute event handling.
3. Out-of-order event rejection without watermark rollback.
4. Minute rollover and OHLCV aggregation.
5. Disconnect/reconnect with an interrupted partial candle.
6. Short and long gaps; no fabricated continuity.
7. Process restart / Durable Object eviction with SQLite state restoration.
8. Outbound WebSocket rotation, backoff, jitter, and repeated upstream failures.
9. API history ordering, pagination/limit validation, and readiness calculation.
10. Load and storage-retention checks.

## Deployment gate

Do not deploy or replace the existing Cloudflare Worker until:
- the implementation exists,
- automated tests pass,
- a staging deployment passes a read-only BTC_USDT soak test,
- the live Android app can compare server candles with its own diagnostics,
- and the user explicitly approves production deployment.

The existing Android release branch and installed v1.163 APK remain untouched.
