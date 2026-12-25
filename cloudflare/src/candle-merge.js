const REQUIRED_FIELDS = [
  "open_time_ms", "open", "high", "low", "close", "volume",
  "first_trade_time_ms", "last_trade_time_ms"
];

function validCompleteCandle(row) {
  if (!row || row.status !== "complete") return false;
  if (!REQUIRED_FIELDS.every((key) => Number.isFinite(row[key]))) return false;
  if (!Number.isSafeInteger(row.open_time_ms) || row.open_time_ms <= 0 || row.open_time_ms % 60_000 !== 0 ||
      !Number.isSafeInteger(row.first_trade_time_ms) || !Number.isSafeInteger(row.last_trade_time_ms) ||
      row.first_trade_time_ms < row.open_time_ms || row.last_trade_time_ms < row.first_trade_time_ms ||
      row.last_trade_time_ms >= row.open_time_ms + 60_000) return false;
  if (row.open <= 0 || row.high <= 0 || row.low <= 0 || row.close <= 0 || row.volume <= 0) return false;
  return row.high >= Math.max(row.open, row.close, row.low) &&
    row.low <= Math.min(row.open, row.close, row.high);
}

function nearlyEqual(a, b) {
  const scale = Math.max(1, Math.abs(a), Math.abs(b));
  return Math.abs(a - b) <= scale * 1e-10;
}

function sameCandle(a, b) {
  return ["open", "high", "low", "close", "volume"].every((key) => nearlyEqual(a[key], b[key])) &&
    a.first_trade_time_ms === b.first_trade_time_ms &&
    a.last_trade_time_ms === b.last_trade_time_ms;
}

/**
 * Merge two independently built complete-candle sets without ever adding
 * their volumes. A minute present in only one valid source can fail over to
 * that source. Conflicting copies are quarantined instead of guessed.
 */
export function mergeCandleSets(primaryRows, backupRows) {
  const primary = new Map();
  const backup = new Map();
  const rejected = { primary: 0, backup: 0 };

  for (const [rows, target, label] of [
    [primaryRows, primary, "primary"],
    [backupRows, backup, "backup"]
  ]) {
    for (const row of Array.isArray(rows) ? rows : []) {
      if (!validCompleteCandle(row)) {
        rejected[label] += 1;
        continue;
      }
      const previous = target.get(row.open_time_ms);
      if (!previous || row.last_trade_time_ms > previous.last_trade_time_ms) {
        target.set(row.open_time_ms, row);
      }
    }
  }

  const timestamps = new Set([...primary.keys(), ...backup.keys()]);
  const candles = [];
  const conflicts = [];
  for (const openTime of [...timestamps].sort((a, b) => a - b)) {
    const a = primary.get(openTime);
    const b = backup.get(openTime);
    if (a && b) {
      if (!sameCandle(a, b)) {
        conflicts.push({ open_time_ms: openTime, reason: "source_candle_conflict" });
        continue;
      }
      candles.push({ ...a, selected_source: "corroborated" });
    } else if (a) {
      candles.push({ ...a, selected_source: "primary" });
    } else if (b) {
      candles.push({ ...b, selected_source: "backup" });
    }
  }

  let contiguousTail = candles.length ? 1 : 0;
  for (let i = candles.length - 1; i > 0; i--) {
    if (candles[i].open_time_ms - candles[i - 1].open_time_ms !== 60_000) break;
    contiguousTail += 1;
  }
  return { candles, conflicts, rejected, contiguous_closed_candles: contiguousTail };
}
