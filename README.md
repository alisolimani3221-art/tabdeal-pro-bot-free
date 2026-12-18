# Tabdeal Pro Bot Free

Android APK build and Tabdeal USDT-margined futures market analyzer.

## Current development status (1.145)
- Active validation branch: `fix/v1.140-recover-internal-stream-halt-as-data-gap`. App/build/diagnostics version is 1.145 (Android versionCode 1145).
- v1.145 invalidates the active candle-analysis window when a late/out-of-order trade is rejected, while retaining verified closed history for diagnostics and requiring a fresh contiguous warm-up.
- The current policy is manual: data-only monitoring and the paper engine start only after their respective explicit button actions. Relaunch restores the saved symbol and intent but never starts either worker automatically.
- v1.114 targets stale-worker reuse after stop/crash, distinguishes independent read-only monitoring from shared paper-stream monitoring, and imports a valid legacy JSON candle cache into the durable SQLite archive before starting the independent monitor.
- Archived candle count is historical storage only; it is never substituted for the contiguous analysis window required for indicators or the 23-candle entry gate. A confirmed data gap requires fresh contiguous warm-up because no validated public historical kline endpoint is available.
- The strict WebSocket TLS path and cancellation fixes are code-level mitigations, not proof of stable connectivity on the user's Android device. The v1.114 build is not considered ready until regression tests, signed APK verification, and device checks pass.
- Live exchange order placement remains disabled.

## Historical v1.96 behavior — superseded by manual startup policy
- The v1.96 branch experimented with automatic startup. That behavior is superseded by the v1.100+ manual-start policy and is not part of the current v1.114 target.
- The current build must not start monitoring or the paper engine automatically on a clean install or app resume.
- No verified historical BTC kline endpoint is available; a fresh install must collect 23 contiguous closed one-minute candles from live public trades before evaluating entries. Candles are never fabricated and live exchange orders remain disabled.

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
- A read-only WebSocket probe observed a redacted Tabdeal trade-event schema; this is empirical, not an official inner-message contract. See `TRADE_STREAM_SCHEMA.md`.
- A conservative paper-trading engine uses closed-candle indicators, a 0.5% maximum risk budget per simulated trade, at most 3x simulated leverage, stop-loss and take-profit. It never submits exchange orders.
- The all-market scanner ranks order-book snapshots by spread only; it does not pretend that order-book data is a technical trading signal.
- `tabdeal_trade.py` contains a separate futures adapter for authenticated read-only account/position/order queries. All mutating order, SL/TP, and close paths remain blocked until exchange-side behavior and protection can be independently verified; the Android automatic runner is paper-only.

## Build APK
The `.github/workflows/android.yml` workflow runs compilation, regression tests, Tabdeal read-only API checks, a scan of active futures order books, a read-only trade-stream probe, Android packaging, persistent-keystore signing, certificate verification, APK content checks, and artifact upload. A successful run is required before treating an APK as installable. The workflow expects the repository secret `ANDROID_SIGNING_BUNDLE_BASE64` to contain the established release keystore bundle. Artifacts are retained for 14 days.

## Safety
The current Android app and paper-trading engine do not submit live orders. The trade adapter exposes authenticated read-only queries; every mutating order, SL/TP, and close path remains blocked and is not wired into the app. Do not enable automatic live trading until exchange-side order behavior, symbol precision/minimums, position reconciliation, protective stop/target placement, restart recovery, and emergency-close behavior are tested against the actual account. Never put exchange API secrets in source files or commit them to this public repository. Paper results do not guarantee future performance.

The on-device stream only runs while the app remains active; Android may suspend it in the background, so it is not an always-on cloud service.

## Always-on read-only market monitor
A separate Docker Compose read-only Tabdeal order-book monitor is provided in `SERVER_PAPER_TRADING.md`. It checks documented public endpoints and reports bid/ask/midpoint estimates only. It does not create signals or simulated/live orders. A Linux VPS is required for continuous operation.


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
