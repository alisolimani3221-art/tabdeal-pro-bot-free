import test from "node:test";
import assert from "node:assert/strict";
import { diagnoseStream } from "../src/diagnostics.js";

test("diagnosis identifies abnormal websocket close without inventing its network cause", () => {
  const result = diagnoseStream({ upstream: "disconnected", reconnect_failures: 2, last_error: null,
    socket_diagnostics: { last_close_code: 1006, last_close_reason: "", last_disconnect_cause: "upstream_close" } });
  assert.equal(result.code, "abnormal_websocket_close");
  assert.equal(result.certainty, "high");
  assert.match(result.recommended_action, /نه علت شبکه‌ای دقیق را/);
});

test("diagnosis identifies invalid payloads when messages arrive but trades are rejected", () => {
  const result = diagnoseStream({ upstream: "connected", reconnect_failures: 0,
    last_accepted_trade_time_ms: Date.now() - 60_000,
    socket_diagnostics: { last_message_time_ms: Date.now(), invalid_message_count: 7, last_invalid_message_reason: "symbol_mismatch" } });
  assert.equal(result.code, "message_validation_rejection");
  assert.equal(result.certainty, "high");
  assert.match(result.evidence.join(" "), /symbol_mismatch/);
});

test("diagnosis does not mistake non-trade websocket frames for rejected trades", () => {
  const result = diagnoseStream({ upstream: "connected", reconnect_failures: 0,
    last_accepted_trade_time_ms: Date.now() - 60_000,
    socket_diagnostics: { last_message_time_ms: Date.now(), invalid_message_count: 12,
      last_invalid_message_reason: "missing_trade_object",
      trade_validation_rejection_count: 0, last_trade_validation_rejection_reason: null } });
  assert.equal(result.code, "insufficient_evidence");
  assert.notEqual(result.code, "message_validation_rejection");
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


test("diagnosis identifies a confirmed Durable Object instance restart", () => {
  const result = diagnoseStream({ upstream: "connected", reconnect_failures: 0,
    last_accepted_trade_time_ms: Date.now(), socket_diagnostics: {
      instance_restart_detected: true, previous_instance_id: "old-instance",
      instance_id: "new-instance", instance_boot_count: 2 } });
  assert.equal(result.code, "durable_object_instance_restarted");
  assert.equal(result.certainty, "high");
  assert.match(result.recommended_action, /علت دقیق راه‌اندازی مجدد/);
});

test("diagnosis detects a replaced session without a recorded close event", () => {
  const result = diagnoseStream({ upstream: "connected", reconnect_failures: 0,
    last_accepted_trade_time_ms: Date.now(), socket_diagnostics: {
      previous_session_missing_close: true, previous_session_id: "old-session", last_session_id: "new-session" } });
  assert.equal(result.code, "previous_session_lost_without_close_event");
  assert.equal(result.certainty, "high");
  assert.match(result.recommended_action, /قابل اثبات نیست/);
});


test("diagnosis identifies a confirmed WebSocket connection handshake timeout", () => {
  const result = diagnoseStream({ upstream: "disconnected", reconnect_failures: 1,
    last_error: "upstream_connect_timeout",
    socket_diagnostics: { last_disconnect_cause: "websocket_connect_timeout" } });
  assert.equal(result.code, "websocket_connect_timeout");
  assert.equal(result.certainty, "high");
  assert.match(result.title, /۳۰ ثانیه‌ای/);
  assert.match(result.recommended_action, /علت شبکه‌ای دقیق/);
});
