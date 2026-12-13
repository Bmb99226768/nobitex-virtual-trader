"""Shared-capital multi-market portfolio replay; OHLCV only, no live orders."""
from __future__ import annotations
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Mapping
from virtual_trader.risk import calculate_position_size
from virtual_trader.trailing_stop import initial_stop


@dataclass(frozen=True)
class PortfolioConfig:
    initial_cash: float = 5_000_000.0
    max_positions: int = 3
    risk_percent_per_trade: float = 2.0
    max_position_fraction: float = 1 / 3
    fee_rate: float = 0.0025
    slippage_bps: float = 50.0
    min_price_toman: float = 1000.0
    max_price_toman: float = 500000.0
    initial_stop_atr_multiple: float = 2.0
    support_buffer_atr: float = 0.25
    trailing_activation_atr: float = 2.0
    trailing_atr_multiple: float = 2.0
    structure_buffer_atr: float = 0.25
    scan_interval_seconds: int = 900

    def __post_init__(self):
        if not math.isfinite(self.initial_cash) or self.initial_cash <= 0:
            raise ValueError("initial_cash must be positive and finite")
        if not 1 <= self.max_positions <= 3:
            raise ValueError("max_positions must be 1..3")
        if not 0 < self.risk_percent_per_trade <= 2:
            raise ValueError("risk_percent_per_trade must be in (0, 2]")
        if self.max_positions * self.risk_percent_per_trade > 6.000001:
            raise ValueError("Nominal open risk exceeds 6 percent")
        if not 0 < self.max_position_fraction <= 1:
            raise ValueError("max_position_fraction must be in (0, 1]")
        if not 0 <= self.fee_rate < 1 or not 0 <= self.slippage_bps < 10000:
            raise ValueError("Invalid fee or slippage")
        if not 0 < self.min_price_toman < self.max_price_toman:
            raise ValueError("Invalid price bounds")
        if (
            not isinstance(self.scan_interval_seconds, int)
            or isinstance(self.scan_interval_seconds, bool)
            or self.scan_interval_seconds < 300
            or self.scan_interval_seconds % 300 != 0
        ):
            raise ValueError("scan_interval_seconds must be a positive multiple of 300 seconds")


def _bars(rows):
    by_time = {}
    for raw in rows or ():
        if not isinstance(raw, Mapping) or raw.get("is_closed") is False:
            continue
        try:
            row = {k: float(raw[k]) for k in ("time","open","high","low","close","volume")}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in row.values()):
            continue
        if row["time"] <= 0 or min(row[k] for k in ("open","high","low","close")) <= 0 or row["volume"] < 0:
            continue
        if row["low"] > min(row["open"],row["close"]) or row["high"] < max(row["open"],row["close"]):
            continue
        by_time[int(row["time"])] = row
    return [by_time[t] for t in sorted(by_time)]


def _risk_context(decision):
    ctx = decision.get("risk_context") or {}
    try:
        atr = float(ctx["atr_5m"])
        lows = [float(r["low"]) for r in (ctx.get("recent_candles_5m") or [])[-20:] if r.get("low") is not None]
        if not math.isfinite(atr) or atr <= 0 or len(lows) < 16:
            return None
        return atr, min(lows), min(lows[-5:])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def replay_portfolio(markets: Mapping[str, Mapping], *, signal_fn_factory: Callable, config=None):
    """Use one cash balance, at most three positions and next-open fills."""
    cfg = config or PortfolioConfig()
    data, callbacks, timeline = {}, {}, defaultdict(list)
    for raw_symbol, bundle in markets.items():
        symbol = str(raw_symbol).upper()
        if not symbol.endswith("IRT") or not symbol[:-3].isalnum():
            continue
        frames = bundle.get("timeframes") or {}
        frame = frames.get("5m") or frames.get("5") or {}
        rows = [b for b in _bars(frame.get("candles") or [])
                if cfg.min_price_toman < b["close"] < cfg.max_price_toman]
        if len(rows) < 30:
            continue
        data[symbol] = rows
        callbacks[symbol] = signal_fn_factory(symbol, bundle)
        for i, bar in enumerate(rows):
            timeline[int(bar["time"])].append((symbol, i, bar))
    if not timeline:
        raise ValueError("No eligible IRT markets with at least 30 closed 5m candles")

    cash, positions, pending, pending_sells = cfg.initial_cash, {}, {}, set()
    trades, events, curve = [], [], []
    diagnostic_candidates = []
    fees_total, decisions, max_open = 0.0, 0, 0
    rejected = defaultdict(int)
    signal_diagnostics = {
        "actions": defaultdict(int),
        "setup_stages": defaultdict(int),
        "opportunity_stages": defaultdict(int),
        "analysis_statuses": defaultdict(int),
        "timeframe_statuses": {},
        "explosive_opportunity_stages": defaultdict(int),
        "fast_momentum_stages": defaultdict(int),
        "opportunity_blocks": defaultdict(int),
        "opportunity_reasons": defaultdict(int),
        "setup_reasons": defaultdict(int),
        "signal_evaluation_errors": defaultdict(int),
        "buy_signals": 0,
    }
    last_prices = {}
    slip = cfg.slippage_bps / 10000

    def _record_signal_diagnostics(decision):
        if not isinstance(decision, Mapping):
            signal_diagnostics["actions"]["invalid_decision"] += 1
            return
        action = str(decision.get("action", "hold")).lower()
        signal_diagnostics["actions"][action] += 1
        if action == "buy":
            signal_diagnostics["buy_signals"] += 1
        for field, counter in (
            ("setup_stage", "setup_stages"),
            ("opportunity_stage", "opportunity_stages"),
            ("analysis_status", "analysis_statuses"),
            ("explosive_opportunity_stage", "explosive_opportunity_stages"),
            ("fast_momentum_stage", "fast_momentum_stages"),
        ):
            value = decision.get(field)
            signal_diagnostics[counter][str(value if value is not None else "unknown")] += 1
        statuses = decision.get("timeframe_statuses") or {}
        if isinstance(statuses, Mapping):
            for timeframe, status in statuses.items():
                counter = signal_diagnostics["timeframe_statuses"].setdefault(
                    str(timeframe), defaultdict(int)
                )
                counter[str(status if status is not None else "unknown")] += 1
        for field, counter_name in (
            ("opportunity_blocks", "opportunity_blocks"),
            ("opportunity_reasons", "opportunity_reasons"),
            ("setup_reasons", "setup_reasons"),
        ):
            values = decision.get(field) or []
            if isinstance(values, (list, tuple, set)):
                for value in values:
                    signal_diagnostics[counter_name][str(value)] += 1

    def close(symbol, raw_price, timestamp, reason):
        nonlocal cash, fees_total
        p = positions.pop(symbol)
        fill = raw_price * (1 - slip)
        gross = p["qty"] * fill
        fee = gross * cfg.fee_rate
        proceeds = gross - fee
        cash += proceeds
        fees_total += fee
        pnl = proceeds - p["entry_cost"]
        trades.append({
            "symbol": symbol, "entry_time": p["entry_time"], "exit_time": int(timestamp),
            "entry_price_toman": p["entry_price"], "exit_price_toman": fill,
            "quantity": p["qty"], "entry_fee_toman": p["entry_fee"],
            "exit_fee_toman": fee, "net_pnl_toman": pnl,
            "net_return_percent": (proceeds / p["entry_cost"] - 1) * 100,
            "exit_reason": reason,
        })
        events.append({"time": int(timestamp), "symbol": symbol, "action": "sell",
                       "price": fill, "reason": reason, "net_pnl_toman": pnl})

    for ts in sorted(timeline):
        current = {s:(i,b) for s,i,b in timeline[ts]}
        # Existing resting stops are tested before any trailing update.
        for symbol in list(positions):
            if symbol not in current:
                continue
            _, bar = current[symbol]
            stop = positions[symbol]["stop"]
            if bar["open"] <= stop:
                close(symbol, bar["open"], ts, "stop_gap")
            elif bar["low"] <= stop:
                close(symbol, stop, ts, "protective_stop")
            elif symbol in pending_sells:
                close(symbol, bar["open"], ts, "strategy_exit")
                pending_sells.discard(symbol)

        due = [s for s,p in pending.items() if s in current and p["signal_time"] < ts]
        due.sort(key=lambda s:(-float(pending[s].get("opportunity_score") or 0), s))
        for symbol in due:
            decision = pending.pop(symbol)
            if len(positions) >= cfg.max_positions:
                rejected["position_cap"] += 1
                continue
            ctx = _risk_context(decision)
            if ctx is None:
                rejected["missing_stop_context"] += 1
                continue
            _, bar = current[symbol]
            raw_entry = bar["open"]
            entry = raw_entry * (1 + slip)
            if not cfg.min_price_toman < entry < cfg.max_price_toman:
                rejected["price_filter"] += 1
                continue
            atr, support, swing = ctx
            try:
                stop = initial_stop(entry_price=raw_entry, support_price=support, atr=atr,
                    atr_multiple=cfg.initial_stop_atr_multiple,
                    support_buffer_atr=cfg.support_buffer_atr)
                risk_budget = cfg.initial_cash * cfg.risk_percent_per_trade / 100
                allocation = min(cfg.initial_cash * cfg.max_position_fraction, cash * (1 - 1e-9))
                sizing = calculate_position_size(
                    entry_price=raw_entry, stop_price=stop, risk_budget=risk_budget,
                    max_position_value=allocation, buy_fee_rate=cfg.fee_rate,
                    sell_fee_rate=cfg.fee_rate, entry_slippage_rate=slip,
                    exit_slippage_rate=slip)
                qty = sizing.quantity
                notional = qty * entry
                fee = notional * cfg.fee_rate
                cost = notional + fee
                if qty <= 0 or cost > cash:
                    rejected["insufficient_cash_or_zero_size"] += 1
                    continue
                cash -= cost
                fees_total += fee
                positions[symbol] = {
                    "qty":qty, "entry_price":entry, "entry_cost":cost,
                    "entry_fee":fee, "entry_time":int(ts), "stop":stop,
                    "atr":atr, "swing":swing, "high":entry, "trailing":False,
                }
                events.append({"time":int(ts),"symbol":symbol,"action":"buy",
                               "price":entry,"stop":stop,"risk_budget_toman":risk_budget})
                max_open = max(max_open, len(positions))
            except (ValueError, ZeroDivisionError):
                rejected["invalid_risk_setup"] += 1

        # Update stop only after current bar has closed. New stop applies next bar.
        for symbol,p in list(positions.items()):
            if symbol not in current:
                continue
            i,bar = current[symbol]
            last_prices[symbol] = bar["close"]
            if int(ts) == p["entry_time"]:
                continue
            p["high"] = max(p["high"], bar["high"])
            if p["high"] >= p["entry_price"] + cfg.trailing_activation_atr*p["atr"]:
                p["trailing"] = True
            if p["trailing"]:
                candidate = max(p["high"]-cfg.trailing_atr_multiple*p["atr"],
                                p["swing"]-cfg.structure_buffer_atr*p["atr"])
                p["stop"] = max(p["stop"], min(candidate, bar["close"]*0.999999))
            decision_close_time = int(ts) + 300
            if decision_close_time % cfg.scan_interval_seconds == 0:
                try:
                    decision = callbacks[symbol](symbol, data[symbol][:i+1], bar)
                    if isinstance(decision, Mapping) and decision.get("action") == "sell":
                        pending_sells.add(symbol)
                    new_ctx = _risk_context(decision) if isinstance(decision, Mapping) else None
                    if new_ctx:
                        p["atr"], _, p["swing"] = new_ctx
                except Exception as exc:
                    rejected["position_signal_error"] += 1
                    signal_diagnostics["signal_evaluation_errors"][type(exc).__name__] += 1

        for symbol,(_,bar) in current.items():
            last_prices[symbol] = bar["close"]
        position_value = sum(p["qty"]*last_prices.get(s,p["entry_price"]) for s,p in positions.items())
        curve.append({"time":int(ts),"cash_toman":cash,"position_value_toman":position_value,
                      "equity_toman":cash+position_value,"open_positions":len(positions)})

        # Signals form at the configured scan boundary; a pending entry is
        # eligible at the next available 5m open after that close.
        decision_close_time = int(ts) + 300
        if decision_close_time % cfg.scan_interval_seconds != 0:
            continue
        for symbol,(i,bar) in current.items():
            if symbol in positions or symbol in pending or symbol in pending_sells:
                continue
            try:
                decision = callbacks[symbol](symbol, data[symbol][:i+1], bar)
                decisions += 1
                _record_signal_diagnostics(decision)
                if isinstance(decision, Mapping):
                    fast_diag = decision.get("fast_momentum_diagnostics") or {}
                    if decision.get("setup_stage") == "buy_confirmed" or fast_diag.get("early_impulse") is True:
                        # Preserve the full early-impulse sample and every confirmed setup for diagnosis.
                        if len(diagnostic_candidates) < 5000:
                            diagnostic_candidates.append({
                                "symbol": symbol, "decision_time": decision.get("decision_time"),
                                "setup_stage": decision.get("setup_stage"),
                                "opportunity_stage": decision.get("opportunity_stage"),
                                "opportunity_score": decision.get("opportunity_score"),
                                "setup_reasons": decision.get("setup_reasons", []),
                                "opportunity_reasons": decision.get("opportunity_reasons", []),
                                "opportunity_blocks": decision.get("opportunity_blocks", []),
                                "timeframe_statuses": decision.get("timeframe_statuses", {}),
                                "fast_momentum": fast_diag,
                                "explosive_opportunity_stage": decision.get("explosive_opportunity_stage"),
                            })
                if isinstance(decision, Mapping) and str(decision.get("action","hold")).lower() == "buy":
                    pending[symbol] = dict(decision, signal_time=int(ts))
            except Exception as exc:
                rejected["signal_evaluation_error"] += 1
                signal_diagnostics["signal_evaluation_errors"][type(exc).__name__] += 1

    for symbol in list(positions):
        close(symbol, data[symbol][-1]["close"], data[symbol][-1]["time"], "end_of_data_liquidation")

    pnls=[t["net_pnl_toman"] for t in trades]
    winners=[x for x in pnls if x>0]
    losers=[x for x in pnls if x<0]
    peak,dd=cfg.initial_cash,0.0
    for point in curve:
        peak=max(peak,point["equity_toman"])
        if peak>0: dd=max(dd,(peak-point["equity_toman"])/peak*100)
    gross_profit,gross_loss=sum(winners),abs(sum(losers))
    return {
        "report_type":"shared_capital_portfolio_backtest",
        "initial_cash_toman":cfg.initial_cash,"final_cash_toman":cash,
        "net_pnl_toman":cash-cfg.initial_cash,
        "net_return_percent":(cash/cfg.initial_cash-1)*100,
        "trade_count":len(trades),"win_rate_percent":len(winners)/len(trades)*100 if trades else 0,
        "profit_factor":gross_profit/gross_loss if gross_loss else (None if not winners else "infinite"),
        "expectancy_toman":sum(pnls)/len(trades) if trades else 0,
        "max_drawdown_percent":dd,"gross_profit_toman":gross_profit,
        "gross_loss_toman":gross_loss,"fees_toman":fees_total,
        "decisions_evaluated":decisions,"markets_replayed":len(data),
        "candles_replayed":sum(map(len,data.values())),
        "max_simultaneous_positions":max_open,"open_positions_at_end":0,
        "rejected_entries":dict(rejected),
        "signal_diagnostics": {
            "evaluated_signals": decisions,
            "buy_signals": signal_diagnostics["buy_signals"],
            "actions": dict(signal_diagnostics["actions"]),
            "setup_stages": dict(signal_diagnostics["setup_stages"]),
            "opportunity_stages": dict(signal_diagnostics["opportunity_stages"]),
            "analysis_statuses": dict(signal_diagnostics["analysis_statuses"]),
            "timeframe_statuses": {
                timeframe: dict(counts)
                for timeframe, counts in signal_diagnostics["timeframe_statuses"].items()
            },
            "explosive_opportunity_stages": dict(signal_diagnostics["explosive_opportunity_stages"]),
            "fast_momentum_stages": dict(signal_diagnostics["fast_momentum_stages"]),
            "opportunity_blocks": dict(signal_diagnostics["opportunity_blocks"]),
            "opportunity_reasons": dict(signal_diagnostics["opportunity_reasons"]),
            "setup_reasons": dict(signal_diagnostics["setup_reasons"]),
            "signal_evaluation_errors": dict(signal_diagnostics["signal_evaluation_errors"]),
        },
        "trades":trades,"events":events,"equity_curve":curve,
        "diagnostic_candidates": diagnostic_candidates,
        "assumptions":{
            "fee_rate_each_side":cfg.fee_rate,"slippage_bps_each_side":cfg.slippage_bps,
            "risk_percent_per_trade_of_initial_capital":cfg.risk_percent_per_trade,
            "max_total_nominal_risk_percent":cfg.max_positions*cfg.risk_percent_per_trade,
            "max_positions":cfg.max_positions,"max_position_value_fraction":cfg.max_position_fraction,
            "signal_scan_interval_seconds":cfg.scan_interval_seconds,
            "signal_at_closed_5m_bar_fill_next_open":True,"stop_updates_apply_from_next_bar":True,
            "order_book_depth_available":False,"real_orders_submitted":0,
        },
    }
