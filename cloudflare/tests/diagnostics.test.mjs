import test from "node:test";
import assert from "node:assert/strict";
import { diagnoseStream } from "../src/diagnostics.js";

test("diagnosis identifies abnormal websocket close without inventing its network cause", () => {
  const result = diagnoseStream({ upstream: "disconnected", reconnect_failures: 2, last_error: null,
    socket_diagnostics: { last_close_code: 1006, last_close_reason: "", last_disconnect_cause: "upstream_close" } });
  assert.equal(result.code, "abnormal_websocket_close");
  assert.equal(result.certainty, "high");
  assert.match(result.recommended_action, /علت شبکه‌ای دقیق را ثابت نمی‌کند/);
});

test("diagnosis identifies invalid payloads when messages arrive but trades are rejected", () => {
  const result = diagnoseStream({ upstream: "connected", reconnect_failures: 0,
    last_accepted_trade_time_ms: Date.now() - 60_000,
    socket_diagnostics: { last_message_time_ms: Date.now(), invalid_message_count: 7, last_invalid_message_reason: "symbol_mismatch" } });
  assert.equal(result.code, "message_validation_rejection");
  assert.equal(result.certainty, "high");
  assert.match(result.evidence.join(" "), /symbol_mismatch/);
});

test("diagnosis reports healthy stream only when the latest trade is fresh", () => {
  const result = diagnoseStream({ upstream: "connected", reconnect_failures: 0,
    last_accepted_trade_time_ms: Date.now(), socket_diagnostics: {} });
  assert.equal(result.code, "stream_healthy");
});

test("diagnosis does not claim an exact cause when evidence is missing", () => {
  const result = diagnoseStream({ upstream: "disconnected", reconnect_failures: 0, last_error: null, socket_diagnostics: {} });
  assert.equal(result.code, "insufficient_evidence");
  assert.equal(result.certainty, "low");
});
