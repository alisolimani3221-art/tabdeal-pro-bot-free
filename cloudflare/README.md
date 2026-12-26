# Tabdeal BTC/USDT Candle Ingest Worker

**Implementation status:** read-only Worker/SQLite Durable Object deployed to the isolated staging Worker. Syntax checks, unit tests, and Wrangler deploy dry-run pass. Live-stream soak testing is underway; Android server-only integration remains in progress; production deployment remains out of scope.

## Endpoints
- Public endpoints are read-only and accept `GET` requests only; other methods return HTTP 405.
- `GET /health` — upstream connection and last accepted trade status.\n- `GET /diagnostics` — evidence-based fault classification, certainty level, observed evidence, and recommended next action.
- `GET /v1/markets/BTC_USDT/candles?interval=1m&limit=100` — complete candles in ascending UTC order (limit 1–500), plus a separate `forming_candle`, `last_price`, `last_trade_time_ms`, and `upstream_connected` snapshot. The forming bucket is never included in the closed `candles` array.
- `GET /v1/markets/BTC_USDT/readiness` — newest uninterrupted run of complete candles and the 23-candle readiness gate, plus the same separate forming-candle/live-mark fields.

## Data correctness
- Connects to `wss://api1.tabdeal.org/special_margin/broadcast/` and sends the plain-text symbol `BTC_USDT` after opening, matching the plain-text subscription format used by the repository's validated Android probe.
- Accepts only a JSON `trade` envelope with an explicit BTC_USDT symbol, positive finite price/quantity, a valid timestamp, and a fresh event-time window.
- The first/reconnected minute is partial and never stored as a complete candle. Missing-minute boundaries break continuity; readiness uses only the newest contiguous stored candles.
- OHLC is ordered by event timestamp, not arrival order. Duplicate sequence IDs in the active candle are rejected.
- A healthy upstream socket is not forcibly rotated: doing so would deliberately discard a forming minute and prevent the 23-candle contiguous readiness gate from being reached. The standard WebSocket API used here does not support DO hibernation. A 5-minute Cron trigger invokes the Durable Object and renews its in-memory activity; Cloudflare documents that each outbound connection or later I/O operation can extend the object's in-memory lifetime, with a 15-minute protection window per operation ([lifecycle documentation](https://developers.cloudflare.com/durable-objects/concepts/durable-object-lifecycle/)). Reconnect alarms are used only after a connection failure and use capped exponential backoff with jitter. A minute is marked complete only when the stream was already connected before that minute began; reconnects inside a minute cannot certify it.
- SQLite stores complete OHLCV rows; the forming candle is persisted separately. No historical candles are fabricated or backfilled.

## Root-cause diagnostics\n- The diagnostics endpoint distinguishes observed facts (for example WebSocket close code 1006, constructor failure, rejected payload reason, or a fresh stream) from uncertain hypotheses. It reports a certainty level and supporting evidence rather than claiming a precise network cause when the upstream provides no such evidence.\n- Message counters and the latest payload-validation rejection reason help distinguish a silent upstream from messages arriving in an unexpected format.\n\n## Local checks
Run `npm install`, `npm run check`, and `npm test` from this directory. A GitHub Actions workflow runs syntax checks, unit tests, and a Wrangler deploy dry-run on pushes and pull requests.

## Staging deployment gate
- No Cloudflare deployment or existing Worker replacement has been performed.
- A staging-only GitHub Actions workflow deploys only from `cloudflare-btc-candle-ingest-design-20261225` and uses the distinct Worker name `tabdeal-btc-candle-ingest-staging`. Changes under `cloudflare/` on that branch run checks and deploy to staging automatically.
- Configure the GitHub repository environment named `staging` with secret `CLOUDFLARE_API_TOKEN` and variable `CLOUDFLARE_ACCOUNT_ID`. Grant the token only the minimum Workers deployment permissions for the staging account.
- Never paste the API token into chat or commit it to the repository.
- After deployment, validate the Durable Object runtime and run a read-only live BTC_USDT soak test before Android integration.
- Production deployment or replacement of any existing Worker requires separate explicit approval.
