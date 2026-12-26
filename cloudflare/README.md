# Tabdeal BTC/USDT Candle Ingest Worker

**Implementation status:** this branch contains an experimental redundant-stream design and the Android-compatible live-candle response contract. Syntax checks, unit tests, and Wrangler deploy dry-run pass. The dual-stream changes have passed a 15-minute read-only two-socket soak; repeated sequence IDs are undergoing an additional identity check. This branch is not deployed to staging or integrated into Android. Production deployment remains out of scope.

## Endpoints
- Public endpoints are read-only and accept `GET` requests only; other methods return HTTP 405.
- `GET /health` — aggregate health for primary and backup streams.\n- `GET /diagnostics` — aggregate and per-stream fault classification, certainty level, observed evidence, and recommended next action.
- `GET /v1/markets/BTC_USDT/candles?interval=1m&limit=100` — complete candles in ascending UTC order (limit 1–500), plus a separately validated `forming_candle`, `last_price`, `last_trade_time_ms`, `upstream_connected`, and `server_time_ms` snapshot. The forming candle is never included in the closed-candle array.
- `GET /v1/markets/BTC_USDT/readiness` — newest uninterrupted run of complete candles and the 23-candle readiness gate, including the same live fields. Readiness is false unless a fresh, complete forming candle is adjacent to the latest closed candle.

## Data correctness
- Primary and backup Durable Objects connect independently to `wss://api1.tabdeal.org/special_margin/broadcast/` and each sends the plain-text symbol `BTC_USDT` after opening. A 15-minute read-only live probe confirmed both sockets received fresh BTC trades throughout the soak. It also observed same-minute reuse of sequence IDs with different payloads; therefore sequence IDs are not treated as unique trade identifiers, and sequence-only deduplication is unsafe.
- Accepts only a JSON `trade` envelope with an explicit BTC_USDT symbol, positive finite price/quantity, a valid timestamp, and a fresh event-time window.
- The first/reconnected minute is partial and never stored as a complete candle. Missing-minute boundaries break continuity; readiness uses only the newest contiguous stored candles.
- OHLC is ordered by event timestamp, not arrival order. Sequence IDs are diagnostic metadata only; a trade is never discarded solely because its sequence ID repeats.
- A healthy upstream socket is not forcibly rotated: doing so would deliberately discard a forming minute and prevent the 23-candle contiguous readiness gate from being reached. A pending WebSocket handshake is bounded by a 30-second timeout and rechecked by a durable alarm; a handshake that never opens is closed and retried with capped exponential backoff. The standard WebSocket API used here does not support DO hibernation. A 5-minute Cron trigger invokes the Durable Object and renews its in-memory activity; Cloudflare documents that each outbound connection or later I/O operation can extend the object's in-memory lifetime, with a 15-minute protection window per operation ([lifecycle documentation](https://developers.cloudflare.com/durable-objects/concepts/durable-object-lifecycle/)). Reconnect alarms are used only after a connection failure and use capped exponential backoff with jitter. A minute is marked complete only when the stream was already connected before that minute began; reconnects inside a minute cannot certify it.
- SQLite stores complete OHLCV rows per stream; the forming candle is persisted separately. The API merger selects one complete source per minute, uses the backup when the primary lacks that minute, and never sums duplicate volumes. It does not merge individual trades or deduplicate between streams by sequence ID. If both sources contain a minute but disagree on OHLCV or event-time bounds, that minute is quarantined and readiness continuity is broken. No historical candles are fabricated or backfilled.

## Root-cause diagnostics
- The diagnostics endpoint distinguishes observed facts (for example WebSocket close code 1006, constructor failure, rejected payload reason, or a fresh stream) from uncertain hypotheses. It reports a certainty level and supporting evidence rather than claiming a precise network cause when the upstream provides no such evidence.\n- Message counters and the latest payload-validation rejection reason help distinguish a silent upstream from messages arriving in an unexpected format.

## Local checks
Run `npm install`, `npm run check`, and `npm test` from this directory. A GitHub Actions workflow runs syntax checks, unit tests, and a Wrangler deploy dry-run on pushes and pull requests.

## Staging deployment gate
- No Cloudflare deployment or existing Worker replacement has been performed.
- The existing staging-only GitHub Actions workflow deploys only from `cloudflare-btc-candle-ingest-design-20261225` and uses the distinct Worker name `tabdeal-btc-candle-ingest-staging`. This experimental branch is not connected to that deployment workflow; no dual-stream deployment has occurred.
- Configure the GitHub repository environment named `staging` with secret `CLOUDFLARE_API_TOKEN` and variable `CLOUDFLARE_ACCOUNT_ID`. Grant the token only the minimum Workers deployment permissions for the staging account.
- Never paste the API token into chat or commit it to the repository.
- After deployment, validate the Durable Object runtime and run a read-only live BTC_USDT soak test before Android integration.
- Production deployment or replacement of any existing Worker requires separate explicit approval.
