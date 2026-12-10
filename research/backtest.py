"""Leakage-resistant OHLCV replay harness for strategy research.

Signals are evaluated only after a candle closes and are filled no earlier
than the next candle open. Costs are explicit required inputs; this module
never calls an exchange or submits real orders.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float
    allocation_fraction: float
    fee_rate: float
    slippage_bps: float
    min_price_toman: float = 1000.0
    max_price_toman: float = 500000.0

    def __post_init__(self):
        if not math.isfinite(self.initial_cash) or self.initial_cash <= 0:
            raise ValueError("initial_cash must be finite and positive")
        if not 0 < self.allocation_fraction <= 1:
            raise ValueError("allocation_fraction must be in (0, 1]")
        if not 0 <= self.fee_rate < 1:
            raise ValueError("fee_rate must be in [0, 1)")
        if not 0 <= self.slippage_bps < 10000:
            raise ValueError("slippage_bps must be in [0, 10000)")
        if not 0 < self.min_price_toman < self.max_price_toman:
            raise ValueError("invalid market price bounds")


def _number(value, field):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be numeric") from None
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


def _normalize(candles):
    rows = []
    for item in candles:
        if not isinstance(item, Mapping):
            continue
        row = {key: _number(item.get(key), key)
               for key in ("time", "open", "high", "low", "close", "volume")}
        if row["time"] <= 0 or min(row[k] for k in ("open", "high", "low", "close")) <= 0 or row["volume"] < 0:
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]):
            continue
        if row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        rows.append(row)
    rows.sort(key=lambda x: x["time"])
    dedup = {int(row["time"]): row for row in rows}
    return [dedup[key] for key in sorted(dedup)]


def _metrics(initial_cash, final_cash, trades, equity_curve, exposure_bars):
    pnls = [trade["net_pnl_toman"] for trade in trades]
    winners = [p for p in pnls if p > 0]
    losers = [p for p in pnls if p < 0]
    gross_profit, gross_loss = sum(winners), abs(sum(losers))
    peak = initial_cash
    max_drawdown = 0.0
    for point in equity_curve:
        peak = max(peak, point["equity_toman"])
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - point["equity_toman"]) / peak * 100)
    return {
        "initial_cash_toman": round(initial_cash, 8),
        "final_cash_toman": round(final_cash, 8),
        "net_return_percent": round((final_cash / initial_cash - 1) * 100, 4),
        "trade_count": len(trades),
        "win_rate_percent": round(len(winners) / len(trades) * 100, 2) if trades else 0.0,
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not winners else "infinite"),
        "expectancy_toman": round(sum(pnls) / len(pnls), 8) if trades else 0.0,
        "max_drawdown_percent": round(max_drawdown, 4),
        "gross_profit_toman": round(gross_profit, 8),
        "gross_loss_toman": round(gross_loss, 8),
        "fees_toman": round(sum(t["entry_fee_toman"] + t["exit_fee_toman"] for t in trades), 8),
        "exposure_bars": exposure_bars,
        "equity_curve": equity_curve,
    }


def replay_symbol(
    symbol: str,
    candles: Iterable[Mapping],
    *,
    signal_fn: Callable[[str, list[dict], dict], Mapping],
    config: BacktestConfig,
) -> dict:
    """Replay one IRT market; signal_fn sees history ending at current close.

    signal_fn returns {"action": "buy"|"sell"|"hold"}. A buy/sell decision
    formed at candle i is executed at candle i+1 open, never candle i close.
    A final pending decision is discarded because no next-bar fill exists.
    """
    symbol = str(symbol).upper()
    if not symbol.endswith("IRT"):
        raise ValueError("Only Nobitex IRT symbols can be replayed")
    rows = _normalize(candles)
    if len(rows) < 2:
        raise ValueError("At least two valid candles are required")

    cash = float(config.initial_cash)
    position = None
    pending = None
    trades = []
    equity = []
    exposure = 0

    for index, row in enumerate(rows):
        if pending is not None:
            action = pending["action"]
            fill_row = row
            if action == "buy" and position is None:
                price = fill_row["open"] * (1 + config.slippage_bps / 10000)
                if config.min_price_toman < price < config.max_price_toman:
                    budget = min(cash, config.initial_cash * config.allocation_fraction)
                    fee = budget * config.fee_rate
                    spend = budget - fee
                    quantity = spend / price
                    if quantity > 0:
                        cash -= budget
                        position = {
                            "quantity": quantity, "entry_price": price,
                            "entry_cost": budget, "entry_fee": fee,
                            "entry_time": int(fill_row["time"]),
                        }
            elif action == "sell" and position is not None:
                price = fill_row["open"] * (1 - config.slippage_bps / 10000)
                gross = position["quantity"] * price
                fee = gross * config.fee_rate
                proceeds = gross - fee
                pnl = proceeds - position["entry_cost"]
                cash += proceeds
                trades.append({
                    "symbol": symbol, "entry_time": position["entry_time"],
                    "exit_time": int(fill_row["time"]),
                    "entry_price_toman": position["entry_price"],
                    "exit_price_toman": price,
                    "quantity": position["quantity"],
                    "entry_fee_toman": position["entry_fee"],
                    "exit_fee_toman": fee,
                    "net_pnl_toman": pnl,
                    "net_return_percent": (proceeds / position["entry_cost"] - 1) * 100,
                    "exit_reason": pending.get("reason", "signal"),
                })
                position = None
            pending = None

        if position is not None:
            exposure += 1
        mark = row["close"]
        unrealized = 0.0 if position is None else position["quantity"] * mark - position["entry_cost"]
        equity.append({
            "time": int(row["time"]),
            "equity_toman": cash + (position["quantity"] * mark if position else 0.0),
            "cash_toman": cash,
            "unrealized_pnl_toman": unrealized,
        })

        # Signal is evaluated after current candle close. Its fill cannot occur
        # until the next iteration, at that next candle's open.
        if index < len(rows) - 1:
            history = rows[:index + 1]
            decision = signal_fn(symbol, history, row)
            if not isinstance(decision, Mapping):
                raise ValueError("signal_fn must return a mapping")
            action = str(decision.get("action", "hold")).lower()
            if action not in {"buy", "sell", "hold"}:
                raise ValueError("signal_fn action must be buy, sell or hold")
            if action == "buy" and position is None:
                pending = {"action": "buy"}
            elif action == "sell" and position is not None:
                pending = {"action": "sell", "reason": str(decision.get("reason", "signal"))}

    # Force-liquidate any open position at the last close with the same explicit
    # slippage/fee model; do not leave unrealized PnL out of final return.
    if position is not None:
        last = rows[-1]
        price = last["close"] * (1 - config.slippage_bps / 10000)
        gross = position["quantity"] * price
        fee = gross * config.fee_rate
        proceeds = gross - fee
        pnl = proceeds - position["entry_cost"]
        cash += proceeds
        trades.append({
            "symbol": symbol, "entry_time": position["entry_time"],
            "exit_time": int(last["time"]), "entry_price_toman": position["entry_price"],
            "exit_price_toman": price, "quantity": position["quantity"],
            "entry_fee_toman": position["entry_fee"], "exit_fee_toman": fee,
            "net_pnl_toman": pnl,
            "net_return_percent": (proceeds / position["entry_cost"] - 1) * 100,
            "exit_reason": "end_of_data_liquidation",
        })
        position = None
        equity[-1]["equity_toman"] = cash
        equity[-1]["cash_toman"] = cash
        equity[-1]["unrealized_pnl_toman"] = 0.0

    summary = _metrics(config.initial_cash, cash, trades, equity, exposure)
    return {
        "symbol": symbol, "candles": len(rows), "trades": trades,
        "metrics": summary, "lookahead_protection": "signal_at_close_fill_next_open",
        "real_orders_submitted": 0,
    }
