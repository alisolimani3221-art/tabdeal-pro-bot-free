# Server-side market data and paper-trading architecture

## Cloudflare candle Worker (v1.166)

The Android paper analyzer now uses the Cloudflare Worker as its sole candle and live-mark source:

`https://tabdeal-btc-candle-ingest-staging.alisolimani3221.workers.dev`

The Worker ingests the upstream public trade stream server-side and publishes:
- `GET /v1/markets/BTC_USDT/readiness` — upstream state, 23-candle continuity gate, latest closed-candle timestamp, and a separate forming-candle snapshot.
- `GET /v1/markets/BTC_USDT/candles?interval=1m&limit=500` — ascending closed OHLCV history plus `forming_candle`, `last_price`, `last_trade_time_ms`, `upstream_connected`, and `server_time_ms`.

The forming candle is not counted as a closed candle. The Android client checks the 23-candle gate, symbol/interval, closed-history continuity, forming-candle adjacency, OHLCV consistency, live-mark freshness against the Worker server clock, and upstream connection state.

**Fail-closed rule:** if the Worker is disconnected, stale, not ready, or returns invalid/incomplete history, the Android analyzer pauses. It does not read local candle caches/SQLite archives and does not fall back to a phone-side Tabdeal WebSocket. The current Worker integration supports BTC_USDT only. The Android standby service uses the same Worker client when the foreground app process is absent; Android may still terminate background services.

The staging Worker API was extended to expose the forming candle and live mark. The staging deployment is not a production deployment. Keep the analyzer paper-only; no live order, SL/TP, or close request is enabled.

## Separate Docker Compose order-book monitor

The Docker Compose service below remains a separate read-only order-book monitor. It uses documented public Tabdeal Futures REST endpoints:
- `/ping`
- `/exchangeInfo`
- `/depth`

It reports bid/ask/midpoint estimates only. It does not create candles, calculate technical signals, simulate entries/exits, or submit real orders. Its midpoint is not a last-trade price or candle close.

## Deploy the order-book monitor on a Linux VPS

1. Clone this repository on the VPS.
2. Copy `.env.paper.example` to `.env` if you want to adjust the scan interval or concurrency.
3. Start it with `docker compose -f docker-compose.paper.yml up -d --build`.
4. Follow logs with `docker compose -f docker-compose.paper.yml logs -f`.
5. Stop it with `docker compose -f docker-compose.paper.yml down`.

## Configuration

- `PAPER_SCAN_SECONDS`: order-book scan interval, minimum 60 seconds (default 300).
- `PAPER_WORKERS`: concurrent public order-book requests, limited to 12.
- `TABDEAL_FUTURES_API`: public Futures REST base URL (defaults to the official Tabdeal endpoint).

A VPS is useful for continuous server-side collection, but neither this order-book monitor nor the paper analyzer places live exchange orders. Paper results do not guarantee future performance.
