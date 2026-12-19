# Voice Assistant for Android (MVP)

Standalone Android companion app for the user's Samsung Galaxy A22 (Android 13).

## MVP goals
- User explicitly starts the assistant while the app is visible.
- A foreground microphone service continues listening while the screen is locked, subject to Android/OEM battery policy.
- Persian voice commands are processed locally where practical.
- Initial allow-listed commands: open Futures Analyzer; navigate to its diagnostics screen; copy/export diagnostics; open ChatGPT and prepare the report for user review.
- Voice enrollment is opt-in. Speaker verification is a convenience gate, not strong authentication; sensitive actions require device unlock or explicit confirmation.
- Stop-listening command and a persistent notification with a stop action are mandatory.

## Android constraints
- Start microphone foreground service only from a user-visible activity and declare the microphone foreground-service type/permission.
- Android 13 notification permission and battery optimization behavior must be handled transparently.
- Do not promise operation after Force Stop, reboot before reactivation, microphone revocation, or OEM process termination.
- Android SpeechRecognizer is not assumed to support indefinite background recognition. Evaluate a bounded AudioRecord + on-device wake-word/command model before choosing implementation.
- No hidden recording, no upload of raw voice by default, and no background capture before the user presses Start.

## Integration and safety
- Keep this app separate from the Futures Analyzer APK and its release pipeline.
- Use Android intents for app launch and documented/explicit integration for diagnostics. Accessibility automation is a last resort and must be user-enabled.
- Clipboard transfer is initiated only by a spoken command; show a confirmation/notification before sending diagnostic text to another app.
- No exchange credentials, no trading API access, and no live-order capability.

## Build milestones
1. Android project skeleton and reproducible debug APK workflow.
2. Start/stop foreground microphone service with persistent notification.
3. Persian command recognition while screen is locked; validate on Galaxy A22.
4. Optional speaker enrollment and verification with clear fallback behavior.
5. Futures Analyzer launch/navigation and safe diagnostic export.
6. ChatGPT handoff and end-to-end device testing.

## Acceptance tests
- Start listening while unlocked; lock screen; issue an allow-listed command through the headset microphone.
- Confirm service notification remains visible and Stop command terminates microphone capture.
- Confirm a different speaker cannot trigger app-navigation commands in enrolled mode (measure false accepts/rejects).
- Confirm diagnostics are not transmitted until the user explicitly requests handoff.
- Confirm no live trading or exchange credentials are accessible to this app.
