# Tabdeal BTC/USDT Candle Ingest Worker

**Implementation status:** first read-only Worker/SQLite Durable Object implementation committed on an isolated branch. It has passed local JavaScript syntax checks and unit tests; Cloudflare runtime validation, staging deployment, and live-stream soak testing are still pending.

## Endpoints
- `GET /health` — upstream connection and last accepted trade status.
- `GET /v1/markets/BTC_USDT/candles?interval=1m&limit=100` — complete candles in ascending UTC order (limit 1–500).
- `GET /v1/markets/BTC_USDT/readiness` — newest uninterrupted run of complete candles and the 23-candle readiness gate.

## Data correctness
- Connects to `wss://api1.tabdeal.org/special_margin/broadcast/` and sends the plain-text symbol `BTC_USDT` after opening, matching the plain-text subscription format used by the repository's validated Android probe.
- Accepts only a JSON `trade` envelope with an explicit BTC_USDT symbol, positive finite price/quantity, a valid timestamp, and a fresh event-time window.
- The first/reconnected minute is partial and never stored as a complete candle. Missing-minute boundaries break continuity; readiness uses only the newest contiguous stored candles.
- OHLC is ordered by event timestamp, not arrival order. Duplicate sequence IDs in the active candle are rejected.
- Socket rotates after 10 minutes; Cron triggers every 5 minutes to wake/check the Durable Object. Reconnects use capped exponential backoff with jitter.
- SQLite stores complete OHLCV rows; the forming candle is persisted separately. No historical candles are fabricated or backfilled.

## Local checks
Run `npm install`, `npm run check`, and `npm test` from this directory. A GitHub Actions workflow runs syntax checks, unit tests, and a Wrangler deploy dry-run on pushes and pull requests.

## Deployment gate
No Cloudflare deployment or existing Worker replacement has been performed. Before Android integration, validate the Durable Object runtime/migration, deploy to a separate staging Worker, and run a read-only live BTC_USDT soak test. Production deployment requires separate explicit approval.
