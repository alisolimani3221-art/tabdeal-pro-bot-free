# Server-side Tabdeal paper engine

## Current staging architecture

The always-on market-data and paper-analysis engine now runs in the Cloudflare Worker Durable Object staging deployment:

- Worker: `tabdeal-btc-candle-ingest-staging`
- Public base URL: `https://tabdeal-btc-candle-ingest-staging.alisolimani3221.workers.dev`
- Market: `BTC_USDT`
- Decision timeframe: `1m`
- Candle source: server-side Tabdeal trade stream only; the Android phone is not the candle source.
- Paper engine: Durable Object SQLite-backed state, restored after isolate restart.
- Scan/tick processing: accepted server trade messages; scheduled Durable Object wake-up and reconnect handling.
- Initial paper capital: 8 USDT.
- Maximum loss per trade: 1 USDT.
- Daily paper loss limit: 3 USDT.
- Maximum leverage: 3x.
- Live exchange orders: disabled. No exchange order API is called.

## Read-only diagnostics

- `GET /health`: upstream connection, candle ingest health and nested paper-engine state.
- `GET /paper/state`: paper engine availability, halt status, balance/equity, open position and closed-trade count.
- `GET /diagnostics`: stream diagnosis and paper-engine state.
- `GET /v1/markets/BTC_USDT/snapshot?interval=1m&limit=500`: atomic server candle snapshot and readiness.
- `GET /v1/markets/BTC_USDT/readiness`: candle readiness summary.

The server engine fails closed on invalid state, stale feed, gaps, persistence errors and invalid recovery. It uses closed one-minute candles for signal analysis; an open/forming candle is not treated as a closed signal candle. A reconnect can pause new entries until the contiguous history is restored. Large gaps or stale restored positions trigger a paper close and halt.

## Deployment and validation

The staging workflow runs syntax checks and the Node test suite, deploys the isolated staging Worker, applies Durable Object code updates immediately, then smoke-tests:
- paper engine is available;
- `paper_only=true`;
- `live_orders_enabled=false`;
- server upstream is connected;
- at least 23 contiguous closed one-minute candles are ready.

This is a staging paper system, not a production or real-trading system. Do not enable live trading through this Worker.

## Legacy VPS order-book monitor

The older Docker Compose service remains a separate read-only order-book monitor. It uses public Tabdeal Futures endpoints such as `/ping`, `/exchangeInfo` and `/depth`. Its midpoint is only an order-book estimate, not a last-trade price or candle close. It is not the current server paper engine.

To run the legacy monitor on a Linux VPS:

1. Clone this repository.
2. Copy `.env.paper.example` to `.env` if configuration changes are needed.
3. Start it with `docker compose -f docker-compose.paper.yml up -d --build`.
4. Follow logs with `docker compose -f docker-compose.paper.yml logs -f`.
5. Stop it with `docker compose -f docker-compose.paper.yml down`.

Configuration:
- `PAPER_SCAN_SECONDS`: scan interval, minimum 60 seconds (default 300).
- `PAPER_WORKERS`: concurrent public order-book requests, limited to 12.
- `TABDEAL_FUTURES_API`: public Futures REST base URL (defaults to the official Tabdeal endpoint).
