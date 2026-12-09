# Tabdeal Pro Bot Free

Android APK build and Tabdeal USDT-margined futures market analyzer.

## Current development status (1.96)
- Active validation branch: `fix/v1.96-auto-start-btc-worker-recovery-20261209`. App/build/diagnostics version is 1.96 (Android versionCode 196).
- Version 1.69 adds guarded logging for unexpected Python paper-worker exceptions. Version 1.70 preserves Python startup failures that derive from BaseException, reports a safety halt distinctly from a generic STOPPED state, and exposes the durable archived-candle count when the contiguous analysis window resets.
- The archived candle total is historical storage only; it is never substituted for the contiguous candle window required by indicators or the 23-candle entry gate. A confirmed data gap still requires fresh contiguous warm-up because no validated public historical kline endpoint is available.
- These source changes do not prove that a native Android process crash is fixed. Native crashes (for example a Java/native signal termination) require the device's Android logcat/FATAL EXCEPTION report. A signed APK is not considered ready until CI, artifact, signing certificate, packaged fonts, and on-device launch are verified.
- Active validation branch: `fix/v1.66-recoverable-data-gap-worker-20261202`. App version in `main.py`, `ai_diagnostics.py`, and `buildozer.spec` is 1.66 (Android versionCode 166), and the Android workflow display name is v1.66.
- Version 1.68 added a guarded Kivy `on_start` lifecycle boundary. Version 1.69 adds a guarded paper-worker thread boundary: unexpected Python worker failures are written to `worker-crash.log` and surfaced in diagnostics. Native Android process crashes still require device logcat evidence. Device acceptance is still required.
- A signed APK is not considered released until the build, certificate fingerprint, packaged fonts, and uploaded artifact are all verified.
- The app reads active futures symbols and current REST order-book snapshots from Tabdeal. The read-only market scan has verified snapshots for all 96 active futures symbols; these are not candles and do not generate technical signals.
- Order-book parsing rejects empty, malformed, crossed, non-finite and unverified-market responses. The tested REST snapshot path is used; an unverified WebSocket depth format is not assumed.
- Persian UI font bundling and RTL support are verified during the Android build.
- The paper simulator now supports up to five live trade-stream subscriptions on one socket, based on a 120-second five-symbol capacity observation. The selected market remains first; a recovered open-position market receives a reserved slot. Each market has its own candle builder and technical snapshot, while the paper engine maintains a shared one-position limit. This does not establish capacity for all 96 symbols.
- The simulator builds one-minute OHLCV candles from the empirically observed public trade stream. Paper entry requires 23 contiguous closed 1m candles, at least three complete 5m bars, and two complete 15m bars. The 5m/15m close structure sets directional bias; the 1m close/SMA10/RSI supplies entry timing. A red candle body does not by itself reverse a rising/falling close structure. Protective stop/target distance uses the larger of 1m ATR and recent 5m true range. Gaps invalidate active history; invalidated or malformed cache files are archived for diagnosis rather than silently deleted. The simulator remains foreground-only and paper-only.
- A recoverable `DATA_GAP` closes any open paper position but no longer terminates the market-data worker; the worker continues collecting fresh trades and can only re-arm the paper engine after the 23-candle continuity gate and risk-limit checks pass. Terminal emergency and loss halts still stop execution.
- The tested public Futures `/klines` route returned HTTP 404 for both `BTC_USDT` and `BTCUSDT`; no historical candle endpoint is currently validated. A gap therefore requires safe live warm-up rather than fabricated historical candles.
- The WebSocket trade payload schema is an empirical observation only; it is not treated as an official contract. See `TRADE_STREAM_SCHEMA.md`.

## Version 1.96 — safe automatic paper startup and socket recovery\n- A clean install starts one BTC paper-only stream after the UI and runtime safety locks are ready. Saved read-only or paper intent is restored on relaunch; an explicit previous stop is respected.\n- The read-only market-data worker checks the transport socket before closing it, preventing a teardown race from dereferencing an already-cleared socket.\n- No verified historical BTC kline endpoint is available in this source; after a fresh install the app must collect 23 contiguous closed one-minute candles from live public trades before evaluating entries. Candles are never fabricated and live exchange orders remain disabled.\n\n## Version 1.49 — Groq conversational assistant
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
