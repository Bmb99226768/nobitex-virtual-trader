"""Position sizing that budgets risk after estimated trading costs.

This module is pure calculation code. It does not place or simulate orders.
"""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class PositionSize:
    quantity: float
    notional: float
    estimated_total_loss: float
    risk_budget: float
    capped_by_allocation: bool


def _rate(name: str, value: float) -> float:
    value = float(value)
    if not isfinite(value) or value < 0 or value >= 1:
        raise ValueError(f"{name} must be finite and in [0, 1)")
    return value


def calculate_position_size(
    *,
    entry_price: float,
    stop_price: float,
    risk_budget: float,
    max_position_value: float,
    buy_fee_rate: float,
    sell_fee_rate: float,
    entry_slippage_rate: float,
    exit_slippage_rate: float,
) -> PositionSize:
    """Return a long position size whose estimated loss stays within risk_budget.

    Fees and slippage are fractions (e.g. 0.001 means 0.1%).
    The result is additionally capped by max_position_value.
    """
    entry = float(entry_price)
    stop = float(stop_price)
    budget = float(risk_budget)
    allocation = float(max_position_value)
    if not all(isfinite(x) for x in (entry, stop, budget, allocation)):
        raise ValueError("All monetary inputs must be finite")
    if entry <= 0 or stop <= 0 or stop >= entry:
        raise ValueError("Require 0 < stop_price < entry_price for a long position")
    if budget <= 0 or allocation <= 0:
        raise ValueError("risk_budget and max_position_value must be positive")

    buy_fee = _rate("buy_fee_rate", buy_fee_rate)
    sell_fee = _rate("sell_fee_rate", sell_fee_rate)
    entry_slip = _rate("entry_slippage_rate", entry_slippage_rate)
    exit_slip = _rate("exit_slippage_rate", exit_slippage_rate)

    effective_entry_cost = entry * (1 + entry_slip) * (1 + buy_fee)
    effective_exit_value = stop * (1 - exit_slip) * (1 - sell_fee)
    loss_per_unit = effective_entry_cost - effective_exit_value
    if loss_per_unit <= 0:
        raise ValueError("Estimated loss per unit must be positive")

    qty_by_risk = budget / loss_per_unit
    qty_by_allocation = allocation / effective_entry_cost
    quantity = min(qty_by_risk, qty_by_allocation)
    notional = quantity * effective_entry_cost
    estimated_loss = quantity * loss_per_unit
    return PositionSize(
        quantity=quantity,
        notional=notional,
        estimated_total_loss=estimated_loss,
        risk_budget=budget,
        capped_by_allocation=qty_by_allocation < qty_by_risk,
    )
