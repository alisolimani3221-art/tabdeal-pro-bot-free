# Tabdeal BTC/USDT Candle Ingest Worker

**Implementation status:** first read-only Worker/SQLite Durable Object implementation committed on an isolated branch. It has passed local JavaScript syntax checks and unit tests; Cloudflare runtime validation, staging deployment, and live-stream soak testing are still pending.

## Endpoints
- Public endpoints are read-only and accept `GET` requests only; other methods return HTTP 405.
- `GET /health` — upstream connection and last accepted trade status.
- `GET /v1/markets/BTC_USDT/candles?interval=1m&limit=100` — complete candles in ascending UTC order (limit 1–500).
- `GET /v1/markets/BTC_USDT/readiness` — newest uninterrupted run of complete candles and the 23-candle readiness gate.

## Data correctness
- Connects to `wss://api1.tabdeal.org/special_margin/broadcast/` and sends the plain-text symbol `BTC_USDT` after opening, matching the plain-text subscription format used by the repository's validated Android probe.
- Accepts only a JSON `trade` envelope with an explicit BTC_USDT symbol, positive finite price/quantity, a valid timestamp, and a fresh event-time window.
- The first/reconnected minute is partial and never stored as a complete candle. Missing-minute boundaries break continuity; readiness uses only the newest contiguous stored candles.
- OHLC is ordered by event timestamp, not arrival order. Duplicate sequence IDs in the active candle are rejected.
- The upstream socket is proactively rotated every 10 minutes. Cloudflare documents that an active outbound WebSocket prevents Durable Object eviction for at most 15 minutes per connection; the socket itself may continue after that window, but eviction protection ends. The 10-minute rotation keeps each connection below that protection window. The standard WebSocket API used here does not support DO hibernation. A 5-minute Cron trigger also wakes/checks the Durable Object. Reconnects use capped exponential backoff with jitter. A minute is marked complete only when the stream was already connected before that minute began; reconnects inside a minute cannot certify it.
- SQLite stores complete OHLCV rows; the forming candle is persisted separately. No historical candles are fabricated or backfilled.

## Local checks
Run `npm install`, `npm run check`, and `npm test` from this directory. A GitHub Actions workflow runs syntax checks, unit tests, and a Wrangler deploy dry-run on pushes and pull requests.

## Staging deployment gate
- No Cloudflare deployment or existing Worker replacement has been performed.
- A manual GitHub Actions workflow deploys only from `cloudflare-btc-candle-ingest-design-20261225` and uses the distinct Worker name `tabdeal-btc-candle-ingest-staging`.
- Configure the GitHub repository environment named `staging` with secret `CLOUDFLARE_API_TOKEN` and variable `CLOUDFLARE_ACCOUNT_ID`. Grant the token only the minimum Workers deployment permissions for the staging account.
- Never paste the API token into chat or commit it to the repository.
- After deployment, validate the Durable Object runtime and run a read-only live BTC_USDT soak test before Android integration.
- Production deployment or replacement of any existing Worker requires separate explicit approval.
