"use strict";

import { rankSignal } from "./strategy.js";

const STOP_ATR = 3.0;
const TARGET_ATR = 8.0;
const MIN_NET_TARGET = 0.10;
const MIN_NET_R = 2.0;

function positive(value, name) {
  if (typeof value === "boolean" || value === null || value === undefined) throw new TypeError(name + " must be positive");
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) throw new TypeError(name + " must be positive");
  return n;
}
function utcDate(now = Date.now()) {
  const d = now instanceof Date ? now : new Date(now);
  if (!Number.isFinite(d.getTime())) throw new TypeError("invalid UTC clock");
  return d.toISOString().slice(0, 10);
}
function timestamp(now = Date.now()) {
  const d = now instanceof Date ? now : new Date(now);
  if (!Number.isFinite(d.getTime())) throw new TypeError("invalid timestamp");
  return d.toISOString();
}
function clone(value) { return value == null ? value : structuredClone(value); }

export class PaperTradingEngine {
  constructor({ capital = 8, riskPercent = 0.5, maxLeverage = 3,
    feeRate = 0.0005, slippageRate = 0.0002, maxLossPercent = 3,
    dailyLossPercent = 1, maxTradeLossUsdt = 1, dailyLossLimitUsdt = 3 } = {}) {
    this.initialCapital = positive(capital, "capital");
    this.cash = this.initialCapital;
    this.riskPercent = Number(riskPercent);
    if (!(this.riskPercent > 0 && this.riskPercent <= 0.5)) throw new TypeError("invalid legacy risk percent");
    const lev = positive(maxLeverage, "max leverage");
    if (!Number.isInteger(lev) || lev > 3) throw new TypeError("max leverage must be 1..3");
    this.maxLeverage = lev;
    this.feeRate = positive(feeRate, "fee rate");
    if (this.feeRate > 0.05) throw new TypeError("fee rate exceeds 5 percent");
    this.slippageRate = Number(slippageRate);
    if (!Number.isFinite(this.slippageRate) || this.slippageRate < 0 || this.slippageRate > 0.01) throw new TypeError("invalid slippage");
    this.maxLossPercent = positive(maxLossPercent, "max loss percent");
    if (this.maxLossPercent > 25) throw new TypeError("invalid max loss percent");
    this.dailyLossPercent = positive(dailyLossPercent, "daily loss percent");
    if (this.dailyLossPercent > 1) throw new TypeError("invalid daily loss percent");
    this.maxTradeLossUsdt = positive(maxTradeLossUsdt, "max trade loss");
    this.dailyLossLimitUsdt = positive(dailyLossLimitUsdt, "daily loss limit");
    this.dailyLossDate = utcDate();
    this.dailyStartEquity = this.initialCapital;
    this.position = null;
    this.lastEntryCandle = null;
    this.closedTrades = [];
    this.scans = 0;
    this.halted = false;
    this.haltReason = null;
    this.haltDetail = null;
    this.entriesPaused = false;
    this.evaluationAudit = { risk_checks_total: 0, risk_checks_passed: 0, duplicate_orders: 0, invalid_data_trades: 0 };
    this.stateSavedAtUtc = timestamp();
  }

  get dailyLossFloor() { return this.dailyStartEquity - this.dailyLossLimitUsdt; }
  get equity() {
    if (!this.position) return this.cash;
    const p = this.position;
    const exit = p.last_price * (p.side === "BULLISH" ? 1 - this.slippageRate : 1 + this.slippageRate);
    const gross = (exit - p.entry) * p.quantity * (p.side === "BULLISH" ? 1 : -1);
    return this.cash + gross - exit * p.quantity * this.feeRate;
  }
  refreshDailyPeriod(now) {
    const current = utcDate(now);
    if (current < this.dailyLossDate && now === undefined) return;
    if (current !== this.dailyLossDate) {
      this.dailyLossDate = current;
      this.dailyStartEquity = positive(this.equity, "daily starting equity");
    }
  }
  exportState() {
    return {
      schema_version: 7, state_saved_at_utc: this.stateSavedAtUtc,
      initial_capital: this.initialCapital, cash: this.cash,
      risk_percent: this.riskPercent, max_leverage: this.maxLeverage,
      fee_rate: this.feeRate, slippage_rate: this.slippageRate,
      max_loss_percent: this.maxLossPercent, daily_loss_percent: this.dailyLossPercent,
      daily_loss_date: this.dailyLossDate, daily_start_equity: this.dailyStartEquity,
      max_trade_loss_usdt: this.maxTradeLossUsdt, daily_loss_limit_usdt: this.dailyLossLimitUsdt,
      position: clone(this.position), last_entry_candle: clone(this.lastEntryCandle),
      closed_trades: clone(this.closedTrades), scans: this.scans,
      halted: this.halted, halt_reason: this.haltReason, halt_detail: this.haltDetail,
      evaluation_audit: { ...this.evaluationAudit }
    };
  }
  static restoreState(state) {
    if (!state || typeof state !== "object" || Array.isArray(state) || state.schema_version !== 7) throw new TypeError("unsupported paper state schema");
    const keys = ["schema_version","state_saved_at_utc","evaluation_audit","initial_capital","cash","risk_percent","max_leverage","fee_rate","slippage_rate","max_loss_percent","daily_loss_percent","daily_loss_date","daily_start_equity","max_trade_loss_usdt","daily_loss_limit_usdt","position","last_entry_candle","closed_trades","scans","halted","halt_reason","halt_detail"].sort();
    if (JSON.stringify(Object.keys(state).sort()) !== JSON.stringify(keys)) throw new TypeError("paper state fields mismatch");
    const engine = new PaperTradingEngine({
      capital: state.initial_capital, riskPercent: state.risk_percent,
      maxLeverage: state.max_leverage, feeRate: state.fee_rate,
      slippageRate: state.slippage_rate, maxLossPercent: state.max_loss_percent,
      dailyLossPercent: state.daily_loss_percent,
      maxTradeLossUsdt: state.max_trade_loss_usdt,
      dailyLossLimitUsdt: state.daily_loss_limit_usdt
    });
    const finite = (v, name, allowZero = false, allowNegative = false) => {
      if (typeof v === "boolean" || v === null || v === undefined || !Number.isFinite(Number(v))) throw new TypeError("invalid " + name);
      const n = Number(v);
      if (!allowNegative && (allowZero ? n < 0 : n <= 0)) throw new TypeError("invalid " + name);
      return n;
    };
    engine.cash = finite(state.cash, "cash", true);
    if (!Number.isSafeInteger(state.scans) || state.scans < 0) throw new TypeError("invalid scan count");
    if (typeof state.halted !== "boolean" || (state.halted && (typeof state.halt_reason !== "string" || !state.halt_reason.trim())) || (!state.halted && state.halt_reason !== null)) throw new TypeError("inconsistent halt state");
    if (state.halted ? (typeof state.halt_detail !== "string" || !state.halt_detail.trim() || state.halt_detail.length > 240) : state.halt_detail !== null) throw new TypeError("invalid halt detail");
    if (typeof state.daily_loss_date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(state.daily_loss_date) || new Date(state.daily_loss_date + "T00:00:00Z").toISOString().slice(0,10) !== state.daily_loss_date) throw new TypeError("invalid daily loss date");
    engine.dailyLossDate = state.daily_loss_date;
    engine.dailyStartEquity = finite(state.daily_start_equity, "daily start equity");
    const auditKeys = ["risk_checks_total","risk_checks_passed","duplicate_orders","invalid_data_trades"].sort();
    if (!state.evaluation_audit || JSON.stringify(Object.keys(state.evaluation_audit).sort()) !== JSON.stringify(auditKeys)) throw new TypeError("invalid evaluation audit");
    for (const value of Object.values(state.evaluation_audit)) if (!Number.isSafeInteger(value) || value < 0) throw new TypeError("invalid evaluation audit counter");
    if (state.evaluation_audit.risk_checks_passed > state.evaluation_audit.risk_checks_total) throw new TypeError("inconsistent evaluation audit");
    engine.evaluationAudit = { ...state.evaluation_audit };
    const savedAt = Date.parse(state.state_saved_at_utc);
    if (typeof state.state_saved_at_utc !== "string" || !Number.isFinite(savedAt) || !/(Z|[+-]\d{2}:\d{2})$/.test(state.state_saved_at_utc) || savedAt > Date.now() + 5000) throw new TypeError("invalid saved timestamp");
    engine.stateSavedAtUtc = new Date(savedAt).toISOString();
    engine.persistedStateAgeSeconds = Math.max(0, (Date.now() - savedAt) / 1000);
    if (state.last_entry_candle !== null) {
      const x = state.last_entry_candle;
      if (!x || Object.keys(x).sort().join(",") !== "open_time,symbol" || typeof x.symbol !== "string" || !/^[A-Z0-9]+_?USDT$/.test(x.symbol) || !Number.isSafeInteger(x.open_time) || x.open_time <= 0) throw new TypeError("invalid last-entry candle");
      engine.lastEntryCandle = { ...x };
    }
    if (state.position !== null) {
      const p = state.position;
      const pkeys = ["symbol","side","entry","last_price","stop","target","quantity","notional","leverage","risk_budget","risk_limit","entry_audit_version","entry_data_validated","entry_candle_open_time","entry_zone_type","entry_zone_low","entry_zone_high","entry_zone_distance_atr","entry_zone_pivot_open_time","fees_entry","score","atr","trailing_active","best_price","max_favorable_price","max_adverse_price","initial_stop_distance","entry_time_utc"].sort();
      if (!p || JSON.stringify(Object.keys(p).sort()) !== JSON.stringify(pkeys)) throw new TypeError("invalid position fields");
      if (typeof p.symbol !== "string" || !/^[A-Z0-9]+_?USDT$/.test(p.symbol) || !["BULLISH","BEARISH"].includes(p.side)) throw new TypeError("invalid position identity");
      if (p.entry_audit_version !== 1 || p.entry_data_validated !== true || typeof p.entry_candle_open_time !== "string" || !p.entry_candle_open_time) throw new TypeError("invalid position entry audit");
      if (!["DEMAND","SUPPLY"].includes(p.entry_zone_type) || !Number.isSafeInteger(p.entry_zone_pivot_open_time) || p.entry_zone_pivot_open_time <= 0 || finite(p.entry_zone_low,"zone low") >= finite(p.entry_zone_high,"zone high") || finite(p.entry_zone_distance_atr,"zone distance",true) > 1) throw new TypeError("invalid position zone audit");
      if (typeof p.trailing_active !== "boolean" || typeof p.entry_time_utc !== "string" || !Number.isFinite(Date.parse(p.entry_time_utc)) || !/(Z|[+-]\d{2}:\d{2})$/.test(p.entry_time_utc)) throw new TypeError("invalid position lifecycle");
      for (const name of ["entry","last_price","stop","target","quantity","notional","risk_budget","risk_limit","fees_entry","atr","best_price","max_favorable_price","max_adverse_price","initial_stop_distance"]) finite(p[name],"position "+name,["risk_budget","risk_limit","fees_entry","initial_stop_distance"].includes(name));
      finite(p.score,"position score",false,true);
      if (!Number.isSafeInteger(p.leverage) || p.leverage < 1 || p.leverage > engine.maxLeverage) throw new TypeError("invalid position leverage");
      const protection = p.side === "BULLISH" ? (p.trailing_active ? p.entry < p.stop && p.stop < p.best_price && p.target < p.best_price : p.stop < p.entry && p.entry < p.target) : (p.trailing_active ? p.best_price < p.stop && p.stop < p.entry && p.best_price < p.target : p.target < p.entry && p.entry < p.stop);
      if (!protection) throw new TypeError("invalid position protection");
      if (Math.abs(p.notional - p.entry*p.quantity) > Math.max(1e-9,Math.abs(p.notional)*1e-8)) throw new TypeError("inconsistent position notional");
      if (Math.abs(p.fees_entry - p.notional*engine.feeRate) > Math.max(1e-9,Math.abs(p.notional*engine.feeRate)*1e-8)) throw new TypeError("inconsistent entry fee");
      if (p.notional/p.leverage > engine.cash + Math.max(1e-9,p.notional*1e-8)) throw new TypeError("position exceeds available margin");
      if (p.risk_budget > p.risk_limit + Math.max(1e-9,Math.abs(p.risk_limit)*1e-8)) throw new TypeError("position exceeds risk limit");
      engine.position = clone(p);
    }
    if (!Array.isArray(state.closed_trades) || state.closed_trades.length > 10000) throw new TypeError("invalid trade history");
    for (const trade of state.closed_trades) {
      if (!trade || typeof trade !== "object" || !["BULLISH","BEARISH"].includes(trade.side) || typeof trade.symbol !== "string" || typeof trade.reason !== "string") throw new TypeError("invalid trade record");
      for (const name of ["entry","exit","quantity","net_pnl"]) finite(trade[name],"trade "+name,name==="net_pnl",name==="net_pnl");
    }
    engine.closedTrades = clone(state.closed_trades);
    engine.scans = state.scans;
    engine.halted = state.halted;
    engine.haltReason = state.halt_reason;
    engine.haltDetail = state.halt_detail;
    if (engine.halted && engine.position) throw new TypeError("halted engine cannot retain a position");
    return engine;
  }

  setEntriesPaused(paused = true) {
    if (typeof paused !== "boolean") throw new TypeError("entries_paused must be boolean");
    this.entriesPaused = paused;
    return { entries_paused: this.entriesPaused, open_position_preserved: this.position !== null };
  }

  close(price, reason) {
    const p = this.position;
    const trigger = positive(price, "exit trigger");
    const exit = trigger * (p.side === "BULLISH" ? 1 - this.slippageRate : 1 + this.slippageRate);
    const gross = (exit - p.entry) * p.quantity * (p.side === "BULLISH" ? 1 : -1);
    const exitFee = exit * p.quantity * this.feeRate;
    this.cash += gross - exitFee;
    const closedAt = timestamp();
    const openedAt = p.entry_time_utc ? Date.parse(p.entry_time_utc) : NaN;
    const elapsed = Number.isFinite(openedAt) ? (Date.parse(closedAt) - openedAt) / 1000 : NaN;
    const duration = Number.isFinite(elapsed) && elapsed >= 0 ? elapsed : null;
    const maxFavorable = positive(p.max_favorable_price ?? p.entry, "maximum favorable price");
    const maxAdverse = positive(p.max_adverse_price ?? p.entry, "maximum adverse price");
    const mfe = p.side === "BULLISH" ? Math.max(0,(maxFavorable-p.entry)/p.entry*100) : Math.max(0,(p.entry-maxFavorable)/p.entry*100);
    const mae = p.side === "BULLISH" ? Math.max(0,(p.entry-maxAdverse)/p.entry*100) : Math.max(0,(maxAdverse-p.entry)/p.entry*100);
    const initialStopDistance = Number(p.initial_stop_distance ?? Math.abs(p.entry-p.stop));
    const exitSources = { STOP_TICK:"LIVE_TICK_PROTECTION", TRAILING_STOP_TICK:"LIVE_TICK_PROTECTION", MAX_TRADE_LOSS:"LIVE_TICK_LOSS_CAP", DATA_GAP:"DATA_GAP_FAIL_CLOSED", DAILY_MAX_LOSS:"DAILY_RISK_LOCK", EMERGENCY_STOP:"OPERATOR_EMERGENCY_STOP" };
    const trade = { ...p,
      max_favorable_price:maxFavorable, max_adverse_price:maxAdverse,
      mfe_percent:mfe, mae_percent:mae,
      initial_stop_distance:initialStopDistance,
      initial_stop_distance_percent:initialStopDistance/p.entry*100,
      exit, exit_trigger_price:trigger, closed_at_utc:closedAt,
      duration_seconds:duration, gross_pnl:gross, fees_exit:exitFee,
      net_pnl:gross-p.fees_entry-exitFee, reason,
      exit_source:String(p.exit_source || exitSources[reason] || "ENGINE_RULE").slice(0,48)
    };
    this.closedTrades.push(trade);
    this.position = null;
    return { event:"CLOSED", trade };
  }
  activateTrailing(p, favourable) {
    const q = p.quantity, entry = p.entry;
    if (p.side === "BULLISH") {
      const floor = (entry + p.fees_entry / q) / ((1 - this.slippageRate) * (1 - this.feeRate));
      if (favourable <= floor) return false;
      p.trailing_active = true; p.best_price = favourable;
      p.stop = Math.max(p.stop, floor, p.best_price - p.atr);
    } else {
      const ceiling = (entry - p.fees_entry / q) / ((1 + this.slippageRate) * (1 + this.feeRate));
      if (favourable >= ceiling) return false;
      p.trailing_active = true; p.best_price = favourable;
      p.stop = Math.min(p.stop, ceiling, p.best_price + p.atr);
    }
    return true;
  }
  ratchetTrailing(p) {
    const q = p.quantity, entry = p.entry;
    if (p.side === "BULLISH") {
      const floor = (entry + p.fees_entry / q) / ((1 - this.slippageRate) * (1 - this.feeRate));
      p.stop = Math.max(p.stop, floor, p.best_price - p.atr);
    } else {
      const ceiling = (entry - p.fees_entry / q) / ((1 + this.slippageRate) * (1 + this.feeRate));
      p.stop = Math.min(p.stop, ceiling, p.best_price + p.atr);
    }
  }
  processTick(symbol, price, now) {
    if (this.halted || !this.position || String(symbol).toUpperCase() !== this.position.symbol) return null;
    const latest = positive(price, "tick price"), p = this.position;
    this.stateSavedAtUtc = timestamp();
    p.last_price = latest;
    if (p.side === "BULLISH") {
      p.max_favorable_price = Math.max(p.max_favorable_price ?? p.entry, latest);
      p.max_adverse_price = Math.min(p.max_adverse_price ?? p.entry, latest);
    } else {
      p.max_favorable_price = Math.min(p.max_favorable_price ?? p.entry, latest);
      p.max_adverse_price = Math.max(p.max_adverse_price ?? p.entry, latest);
    }
    const exit = latest * (p.side === "BULLISH" ? 1 - this.slippageRate : 1 + this.slippageRate);
    const gross = (exit - p.entry) * p.quantity * (p.side === "BULLISH" ? 1 : -1);
    const estimatedNet = gross - p.fees_entry - exit * p.quantity * this.feeRate;
    let event = null;
    if (estimatedNet <= -this.maxTradeLossUsdt) event = this.close(latest, "MAX_TRADE_LOSS");
    else if (p.side === "BULLISH") {
      if (latest <= p.stop) event = this.close(Math.min(p.stop, latest), p.trailing_active ? "TRAILING_STOP_TICK" : "STOP_TICK");
      else if (p.trailing_active) { p.best_price = Math.max(p.best_price, latest); this.ratchetTrailing(p); }
      else if (latest >= p.target) this.activateTrailing(p, latest);
    } else {
      if (latest >= p.stop) event = this.close(Math.max(p.stop, latest), p.trailing_active ? "TRAILING_STOP_TICK" : "STOP_TICK");
      else if (p.trailing_active) { p.best_price = Math.min(p.best_price, latest); this.ratchetTrailing(p); }
      else if (latest <= p.target) this.activateTrailing(p, latest);
    }
    this.refreshDailyPeriod(now);
    if (this.equity <= this.dailyLossFloor) {
      if (this.position) event = this.close(latest, "DAILY_MAX_LOSS");
      this.halted = true; this.haltReason = "DAILY_MAX_LOSS";
      this.haltDetail = "fixed UTC daily paper loss limit reached";
    }
    if (!event && !this.halted) return null;
    return { event: event?.event ?? "STOPPED", trade: event?.trade ?? null,
      halted: this.halted, halt_reason: this.haltReason, cash: this.cash, equity: this.equity };
  }

  processScan(candidates, now) {
    if (this.halted) return { events: [], candidates: [], equity: this.equity, cash: this.cash, open_position: null, closed_trades: this.closedTrades.length, halted: true, halt_reason: this.haltReason };
    this.scans++; this.stateSavedAtUtc = timestamp();
    const ranked = (Array.isArray(candidates) ? candidates : []).map(rankSignal).filter(Boolean).sort((a,b) => b.score - a.score);
    const events = []; let closedThisScan = false;
    if (this.position) {
      const p = this.position;
      const mark = (Array.isArray(candidates) ? candidates : []).find(c => c && c.symbol === p.symbol);
      if (mark) { try { p.last_price = positive(mark.price, "mark price"); } catch {} }
      const current = p.last_price, bar = mark || {};
      let open, high, low;
      try {
        open = positive(bar.candle_open ?? current, "candle open");
        high = positive(bar.candle_high ?? current, "candle high");
        low = positive(bar.candle_low ?? current, "candle low");
        if (!(low <= Math.min(open,current) && Math.max(open,current) <= high)) throw new Error("bad range");
      } catch { open = high = low = current; }
      const bullish = p.side === "BULLISH";
      const hitStop = bullish ? low <= p.stop : high >= p.stop;
      const hitTarget = bullish ? high >= p.target : low <= p.target;
      const stopFill = bullish ? Math.min(p.stop, open) : Math.max(p.stop, open);
      const favourable = bullish ? high : low;
      if (hitStop) { events.push(this.close(stopFill, p.trailing_active ? "TRAILING_STOP" : "STOP")); closedThisScan = true; }
      else if (!p.trailing_active && hitTarget) this.activateTrailing(p, favourable);
      else if (p.trailing_active) {
        p.best_price = bullish ? Math.max(p.best_price, favourable) : Math.min(p.best_price, favourable);
        this.ratchetTrailing(p);
      }
    }
    this.refreshDailyPeriod(now);
    if (this.equity <= this.dailyLossFloor) {
      if (this.position) events.push(this.close(this.position.last_price, "DAILY_MAX_LOSS"));
      this.halted = true; this.haltReason = "DAILY_MAX_LOSS";
      this.haltDetail = "fixed UTC daily paper loss limit reached"; closedThisScan = true;
    }
    if (!this.halted && !this.entriesPaused && !closedThisScan && !this.position && ranked.length && this.cash > 0) {
      const choice = ranked.find(c => !this.lastEntryCandle || this.lastEntryCandle.symbol !== c.symbol || this.lastEntryCandle.open_time !== c.candle_open_time);
      if (choice) {
        const entry = choice.price * (choice.side === "BULLISH" ? 1 + this.slippageRate : 1 - this.slippageRate);
        const stopDistance = STOP_ATR * choice.risk_range;
        const remaining = Math.max(0, this.equity - this.dailyLossFloor);
        const riskCash = Math.min(this.maxTradeLossUsdt, remaining * 0.75);
        const stopFill = choice.side === "BULLISH" ? (entry - stopDistance) * (1 - this.slippageRate) : (entry + stopDistance) * (1 + this.slippageRate);
        const riskPerUnit = Math.abs(entry - stopFill) + (entry + stopFill) * this.feeRate;
        const targetDistance = TARGET_ATR * choice.risk_range;
        const target = choice.side === "BULLISH" ? entry + targetDistance : entry - targetDistance;
        const targetFill = target * (choice.side === "BULLISH" ? 1 - this.slippageRate : 1 + this.slippageRate);
        const targetGross = choice.side === "BULLISH" ? targetFill - entry : entry - targetFill;
        const netReward = targetGross - (entry + targetFill) * this.feeRate;
        if (riskPerUnit > 0 && Number.isFinite(riskPerUnit) && netReward >= MIN_NET_R * riskPerUnit) {
          let quantity = riskCash / riskPerUnit;
          let leverage = choice.volatility_pct <= 1 ? Math.min(3, this.maxLeverage) : choice.volatility_pct <= 2 ? Math.min(2, this.maxLeverage) : 1;
          let notional = quantity * entry;
          const maxMargin = this.cash * 0.25;
          if (notional / leverage > maxMargin) { quantity = maxMargin * leverage / entry; notional = quantity * entry; }
          const netTarget = netReward * quantity;
          const fee = notional * this.feeRate;
          if (quantity > 0 && notional > 0 && notional / leverage <= this.cash && netTarget >= MIN_NET_TARGET && fee < this.cash && notional / leverage <= this.cash - fee) {
            const stop = choice.side === "BULLISH" ? entry - stopDistance : entry + stopDistance;
            const riskBudget = quantity * riskPerUnit;
            const riskOk = Number.isFinite(riskBudget) && riskBudget > 0 && riskBudget <= riskCash + Math.max(1e-12, riskCash * 1e-9) && leverage <= this.maxLeverage && (choice.side === "BULLISH" ? stop < entry && entry < target : target < entry && entry < stop);
            this.evaluationAudit.risk_checks_total++;
            if (riskOk) {
              this.evaluationAudit.risk_checks_passed++;
              this.cash -= fee;
              this.position = {
                symbol: choice.symbol, side: choice.side, entry, last_price: choice.price,
                stop, target, quantity, notional, leverage, risk_budget: riskBudget,
                risk_limit: riskCash, entry_audit_version: 1, entry_data_validated: true,
                entry_candle_open_time: String(choice.candle_open_time),
                entry_zone_type: choice.zone_type, entry_zone_low: choice.zone_low,
                entry_zone_high: choice.zone_high, entry_zone_distance_atr: choice.zone_distance_atr,
                entry_zone_pivot_open_time: choice.zone_pivot_open_time,
                fees_entry: fee, score: choice.score, atr: choice.risk_range,
                trailing_active: false, best_price: choice.price,
                max_favorable_price: entry, max_adverse_price: entry,
                initial_stop_distance: stopDistance, entry_time_utc: timestamp()
              };
              this.lastEntryCandle = { symbol: choice.symbol, open_time: choice.candle_open_time };
              events.push({ event: "OPENED", position: clone(this.position) });
            }
          }
        }
      }
    }
    return { events, candidates: ranked, equity: this.equity, cash: this.cash,
      open_position: clone(this.position), closed_trades: this.closedTrades.length,
      halted: this.halted, halt_reason: this.haltReason };
  }
  emergencyClose(detail = "operator requested emergency stop", exitSource = null) {
    this.halted = true; this.haltReason = "EMERGENCY_STOP";
    this.haltDetail = String(detail).replace(/\s+/g, " ").slice(0, 240) || "unspecified emergency stop";
    if (this.position && typeof exitSource === "string" && exitSource.trim()) this.position.exit_source = exitSource.replace(/\s+/g, " ").slice(0, 48);
    return this.position ? this.close(this.position.last_price, "EMERGENCY_STOP") : { event: "STOPPED", trade: null };
  }
  haltForDataGap(symbol, price) {
    if (this.halted || !this.position || String(symbol).toUpperCase() !== this.position.symbol) return null;
    const latest = positive(price, "reconnect tick");
    this.stateSavedAtUtc = timestamp();
    const p = this.position;
    p.last_price = latest;
    if (p.side === "BULLISH") {
      p.max_favorable_price = Math.max(p.max_favorable_price ?? p.entry, latest);
      p.max_adverse_price = Math.min(p.max_adverse_price ?? p.entry, latest);
    } else {
      p.max_favorable_price = Math.min(p.max_favorable_price ?? p.entry, latest);
      p.max_adverse_price = Math.max(p.max_adverse_price ?? p.entry, latest);
    }
    this.halted = true; this.haltReason = "DATA_GAP";
    this.haltDetail = "market data gap; position flattened at first fresh reconnect tick";
    const closed = this.close(latest, "DATA_GAP");
    return { ...closed, halted: true, halt_reason: this.haltReason, cash: this.cash, equity: this.equity };
  }

  rearmAfterDataGap() {
    if (!this.halted || this.haltReason !== "DATA_GAP" || this.position) throw new Error("DATA_GAP recovery is not available");
    if (utcDate() < this.dailyLossDate) throw new Error("UTC clock rollback");
    this.refreshDailyPeriod();
    if (this.cash <= this.dailyLossFloor) { this.haltReason = "DAILY_MAX_LOSS"; this.haltDetail = "UTC daily paper loss limit remains active"; throw new Error("daily loss limit remains active"); }
    this.halted = false; this.haltReason = null; this.haltDetail = null;
    return { halted: false, rearmed: true, recovery: "fresh_continuous_market_history", live_order_submitted: false };
  }
  dataGapRearmBlockReason(now) {
    if (!this.halted || this.haltReason !== "DATA_GAP") throw new Error("risk readiness is only available during DATA_GAP");
    if (this.position) return "OPEN_POSITION";
    if (!Number.isFinite(this.equity) || this.equity <= 0) return "INSUFFICIENT_EQUITY";
    const currentDate = utcDate(now);
    if (currentDate < this.dailyLossDate) return "UTC_CLOCK_INVALID";
    if (currentDate === this.dailyLossDate && this.cash <= this.dailyLossFloor) return "DAILY_MAX_LOSS";
    return null;
  }
  rearmAfterOperatorStop() {
    if (!this.halted || this.haltReason !== "EMERGENCY_STOP" || this.position) throw new Error("operator-stop recovery is not available");
    this.refreshDailyPeriod();
    if (this.cash <= this.dailyLossFloor) {
      this.haltReason = "DAILY_MAX_LOSS";
      this.haltDetail = "UTC daily paper loss limit remains active";
      throw new Error("daily loss limit remains active");
    }
    this.halted = false; this.haltReason = null; this.haltDetail = null;
    return { halted:false, rearmed:true, live_order_submitted:false };
  }
  dailyResetAvailable(now) {
    return Boolean(this.halted && this.haltReason === "DAILY_MAX_LOSS" && !this.position && Number.isFinite(this.equity) && this.equity > 0 && utcDate(now) > this.dailyLossDate);
  }
  rearmAfterDailyReset(now) {
    if (!this.halted || this.haltReason !== "DAILY_MAX_LOSS" || this.position) throw new Error("daily reset is not available");
    const currentDate = utcDate(now);
    if (currentDate <= this.dailyLossDate) throw new Error("daily loss lock remains active until next UTC day");
    this.refreshDailyPeriod(now);
    this.halted = false; this.haltReason = null; this.haltDetail = null;
    return { halted:false, rearmed:true, daily_period_reset:true, daily_loss_date:this.dailyLossDate, live_order_submitted:false };
  }
  reclassifyInternalSharedStreamExitAsDataGap() {
    if (!this.halted || this.haltReason !== "EMERGENCY_STOP" || this.position ||
        this.haltDetail !== "shared market WebSocket worker exited; position data unavailable") return false;
    this.haltReason = "DATA_GAP";
    this.haltDetail = "shared market WebSocket worker exited; waiting for fresh contiguous one-minute history";
    this.stateSavedAtUtc = timestamp();
    return true;
  }
}
