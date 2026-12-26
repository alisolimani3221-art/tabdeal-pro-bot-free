# Tabdeal Pro Bot Free

Android APK build and Tabdeal USDT-margined futures market analyzer.

## Current development status (1.166)
- Active validation branch: `server-only-candle-feed-20261226`. App/build/diagnostics version is 1.166 (Android versionCode 1166).
- The paper engine's only candle/mark source is the Cloudflare staging Worker at `tabdeal-btc-candle-ingest-staging.alisolimani3221.workers.dev`. The Android app and its standby service do not open a Tabdeal trade WebSocket for candle construction.
- The Worker exposes validated closed one-minute candles and a separate live forming-candle/last-price snapshot. The Android client checks the 23-candle continuity gate, symbol, interval, adjacency, OHLCV validity, upstream state, and freshness using the Worker server clock.
- If the Worker is unavailable, stale, or not ready, the app blocks analysis and entries. It never falls back to local JSON/SQLite candle archives or a phone-side trade stream.
- Server-only integration currently supports BTC_USDT only. Other symbols are rejected instead of silently using a different data source.
- The Android foreground app and standby service share an exclusive process lease; when the UI process is absent, the standby service polls the same Worker. Android background restrictions can still affect service lifetime.
- The current policy remains manual: monitoring and paper trading start only after explicit button actions. Live exchange order placement remains disabled.
- The v1.166 APK is not considered installable until the full regression suite, signed build, APK verification, and device checks pass.

## Historical v1.96 behavior — superseded by manual startup policy
- The v1.96 branch experimented with automatic startup. That behavior is superseded by the v1.100+ manual-start policy and is not part of the current v1.114 target.
- The current build must not start monitoring or the paper engine automatically on a clean install or app resume.
- This historical on-device trade-stream policy is superseded by v1.166 server-only candle ingestion. The current Android app reads the validated history and live mark from the Worker; no local candle fallback is permitted.

## Version 1.49 — Groq conversational assistant
- The in-app multi-turn assistant uses the Groq OpenAI-compatible chat completions API and the `qwen/qwen3.8-27b` model.
- The API key is entered for the current app session only and is not persisted by the app.
- Only a bounded, allow-listed, read-only diagnostics and public-market snapshot is sent; account credentials, balances, positions, and order controls are excluded.
- The assistant cannot place or manage exchange orders.

## Features
- Reads active futures symbols from Tabdeal Futures API.
- Current REST snapshot of best bid/ask and order book (not a continuous trade stream).
- Conservative position-risk calculations (technical signals remain gated on verified candle continuity).
- Persian UI font bundling and RTL support in the Android build.
- The Cloudflare Worker ingests the upstream public trade stream and publishes validated one-minute candles. The Android app consumes only the Worker HTTP API; it does not subscribe directly to the exchange trade stream.
- A conservative paper-trading engine uses closed-candle indicators, a 0.5% maximum risk budget per simulated trade, at most 3x simulated leverage, stop-loss and take-profit. It never submits exchange orders.
- The all-market scanner ranks order-book snapshots by spread only; it does not pretend that order-book data is a technical trading signal.
- `tabdeal_trade.py` contains a separate futures adapter for authenticated read-only account/position/order queries. All mutating order, SL/TP, and close paths remain blocked until exchange-side behavior and protection can be independently verified; the Android automatic runner is paper-only.

## Build APK
The `.github/workflows/android.yml` workflow runs compilation, regression tests, Tabdeal read-only API checks, a scan of active futures order books, a read-only trade-stream probe, Android packaging, persistent-keystore signing, certificate verification, APK content checks, and artifact upload. A successful run is required before treating an APK as installable. The workflow expects the repository secret `ANDROID_SIGNING_BUNDLE_BASE64` to contain the established release keystore bundle. Artifacts are retained for 14 days.

## Safety
The current Android app and paper-trading engine do not submit live orders. The trade adapter exposes authenticated read-only queries; every mutating order, SL/TP, and close path remains blocked and is not wired into the app. Do not enable automatic live trading until exchange-side order behavior, symbol precision/minimums, position reconciliation, protective stop/target placement, restart recovery, and emergency-close behavior are tested against the actual account. Never put exchange API secrets in source files or commit them to this public repository. Paper results do not guarantee future performance.

The Cloudflare Worker owns upstream candle ingestion. The Android foreground app and standby service poll the Worker; this does not guarantee uninterrupted operation if Android or the device manufacturer terminates the service.

## Always-on read-only market monitor
The Cloudflare Worker candle service and the separate Docker Compose read-only order-book monitor are documented in `SERVER_PAPER_TRADING.md`. The Worker publishes validated candles/live mark for the paper analyzer; the Docker monitor remains order-book-only. Neither service submits exchange orders.


## Version 1.32 – Android Keystore varargs fix

Pass AES-GCM block mode and padding as scalar PyJNIus varargs (`setBlockModes("GCM")` and `setEncryptionPaddings("NoPadding")`) instead of wrapping them in Python lists. This avoids the nested-sequence conversion path that can raise `Could not construct a Java String[]`. Credentials remain encrypted with Android Keystore AES-256-GCM; there is no plaintext fallback. Device-level validation is still required.


## Version 1.33 – read-only account API connection hardening

The account reader now uses a dedicated verified TLS session on Android, synchronizes the signed-request timestamp against Tabdeal's public futures server-time endpoint, and includes a 10-second receive window. Account access remains GET-only; no order placement or withdrawal endpoints are used. The CI tests validate signing and server-time parsing; a real Android device test is still required.


### Worker crash reporting regression test

Worker-thread error messages are marshalled to Kivy's main thread with `Clock.schedule_once`; lifecycle tests execute the scheduled callback explicitly so they verify both thread-safe dispatch and the user-visible diagnostic.


## Version 1.136 – WebSocket late-frame watchdog race

Serialize WebSocket trade, ping, and pong callbacks with stale-socket shutdown. Frames arriving after a socket is marked closing are ignored, preventing stale callbacks from refreshing connection-health timestamps after disconnect. Adds deterministic regression coverage for both watchdog/message race orderings and on-close late-frame rejection. Market data remains read-only; paper-only trading safeguards and candle-gap fail-closed behavior are unchanged. Android APK signing and device validation are performed by the v1.136 release workflow.


## Version 1.142 – Raw WebSocket callback diagnostics

Reclassify only the exact internal shared-market-stream worker-exit condition as a paused `DATA_GAP` during startup recovery, and only when there is no open paper position. The engine remains halted until the existing fresh contiguous one-minute candle warmup and risk checks pass. Genuine manual emergency stops and other halt reasons remain unchanged. The shared read-only market collector is preserved during paper-engine safety halts. Full regression and read-only exchange API probes passed; Android APK packaging is run separately for this branch.

- v1.142 diagnostics: tolerate older/shared-stream health snapshots that do not expose raw callback telemetry yet.


## Version 1.143 – Paper performance evaluation

- Adds a read-only evaluation of closed paper trades: net PnL after fees, win rate, profit factor, maximum drawdown, and observation period.
- Manual-review readiness requires at least 100 closed trades, 30 days of observations, positive net PnL, profit factor >= 1.30, maximum drawdown <= 5%, complete risk-compliance evidence, and zero duplicate-order / invalid-data-trade audit counts.
- Missing safety audit counters fail closed as unverified. Evaluation never grants live-trading permission; live orders remain disabled.
