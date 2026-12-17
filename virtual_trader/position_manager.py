"""Position supervision that advances stops and simulates exits on order-book depth.

All trailing parameters are explicit inputs because final calibration is still
pending historical Nobitex backtesting. A stop trigger is not a guaranteed fill.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .explosive_engine import evaluate_explosive_exit

from .trailing_stop import StopState, advance_trailing_stop, initial_stop


@dataclass(frozen=True)
class PositionManagerConfig:
    initial_atr_multiple: float
    support_buffer_atr: float
    activation_atr: float
    trail_atr_multiple: float
    structure_buffer_atr: float
    break_even_activation_r: float = 1.0
    break_even_exit_slippage_rate: float = 0.001

    def __post_init__(self):
        values = (
            self.initial_atr_multiple, self.support_buffer_atr,
            self.activation_atr, self.trail_atr_multiple,
            self.structure_buffer_atr, self.break_even_activation_r,
            self.break_even_exit_slippage_rate,
        )
        if any(v <= 0 for v in (self.initial_atr_multiple,
                                self.trail_atr_multiple)) or any(
            v < 0 for v in (self.support_buffer_atr, self.activation_atr,
                            self.structure_buffer_atr,
                            self.break_even_activation_r,
                            self.break_even_exit_slippage_rate)
        ):
            raise ValueError("Invalid position-manager parameters")


def supervise_position(broker, symbol, *, current_price, atr, support_price,
                       confirmed_swing_low, order_book, fee_rate, timestamp,
                       config: PositionManagerConfig):
    """Update one open position and execute a simulated exit if its stop triggers."""
    position = broker.positions.get(symbol)
    if position is None:
        return {"status": "no_position", "exit_order": None}
    if position.stop_price is None:
        stop = initial_stop(
            entry_price=float(position.average_entry_price),
            support_price=support_price,
            atr=atr,
            atr_multiple=config.initial_atr_multiple,
            support_buffer_atr=config.support_buffer_atr,
        )
        position.stop_price = type(position.average_entry_price)(str(stop))
    entry = float(position.average_entry_price)
    original_stop = float(position.initial_stop_price or position.stop_price)
    initial_risk = entry - original_stop
    high_watermark = max(float(position.high_watermark or entry), float(current_price))
    # average_entry_price already includes the buy fee in the paper broker.
    # Lift the stop to net break-even only after a full initial 1R move.
    break_even_stop = entry / (
        (1.0 - float(fee_rate)) *
        (1.0 - config.break_even_exit_slippage_rate)
    )
    protective_stop = float(position.stop_price)
    if initial_risk > 0 and high_watermark >= entry + initial_risk * config.break_even_activation_r:
        protective_stop = max(protective_stop, break_even_stop)

    state = StopState(
        entry_price=entry,
        stop_price=protective_stop,
        high_watermark=float(position.high_watermark or position.average_entry_price),
        active=position.trailing_active,
        exit_triggered=position.stop_exit_triggered,
    )
    updated = advance_trailing_stop(
        state, current_price=current_price, atr=atr,
        swing_low=confirmed_swing_low,
        activation_atr=config.activation_atr,
        trail_atr_multiple=config.trail_atr_multiple,
        structure_buffer_atr=config.structure_buffer_atr,
    )
    position.stop_price = type(position.stop_price)(str(updated.stop_price))
    position.high_watermark = type(position.average_entry_price)(str(updated.high_watermark))
    position.trailing_active = updated.active
    position.stop_exit_triggered = updated.exit_triggered
    if not updated.exit_triggered:
        return {"status": "holding", "stop_price": str(position.stop_price),
                "high_watermark": str(position.high_watermark), "exit_order": None}
    # The simulator consumes current bid levels; it does not pretend the stop
    # itself is an executable price or guarantee a complete fill.
    order = broker.submit_market_sell(
        symbol, order_book, quantity=position.quantity,
        fee_rate=fee_rate, timestamp=timestamp,
    )
    return {"status": "exit_submitted", "stop_price": str(position.stop_price),
            "high_watermark": str(position.high_watermark), "exit_order": order}



def supervise_explosive_position(
    broker, symbol, *, current_price, order_book, fee_rate, timestamp,
    return_5m_percent, orderbook_imbalance, below_micro_support=False,
    protective_atr=None, protective_atr_multiple=1.5,
    minimum_locked_profit_percent=2.0, exit_slippage_rate=0.001,
):
    """Apply explosive-wave exit decisions to an existing paper position.

    Partial/full exits are simulated against current bid depth. A profit-protect
    stop can only move upward; regular stop supervision remains responsible for
    triggering that stop and simulating its fill.
    """
    position = broker.positions.get(symbol)
    if position is None:
        return {"status": "no_position", "decision": None, "exit_order": None}

    decision = evaluate_explosive_exit(
        entry_price=position.average_entry_price,
        current_price=current_price,
        peak_price=position.high_watermark or position.average_entry_price,
        return_5m_percent=return_5m_percent,
        orderbook_imbalance=orderbook_imbalance,
        below_micro_support=below_micro_support,
        partial_taken=position.explosive_partial_taken,
    )
    action = decision.get("action")
    if action in {"invalid_data", "hold"}:
        return {"status": action, "decision": decision, "exit_order": None}

    if action == "protect_profit":
        # Lock a minimum net gain after fees/slippage once the short-wave
        # threshold is reached. The stop may only move upward.
        fee = Decimal(str(fee_rate))
        slip = Decimal(str(exit_slippage_rate))
        target = Decimal(str(minimum_locked_profit_percent)) / Decimal("100")
        net_lock_stop = (
            position.average_entry_price * (Decimal("1") + target)
            / ((Decimal("1") - fee) * (Decimal("1") - slip))
        )
        candidate = net_lock_stop
        if protective_atr is not None:
            atr = Decimal(str(protective_atr))
            multiple = Decimal(str(protective_atr_multiple))
            if atr > 0 and multiple > 0:
                atr_candidate = Decimal(str(position.high_watermark or current_price)) - atr * multiple
                if atr_candidate > candidate:
                    candidate = atr_candidate
        previous = position.stop_price or Decimal("0")
        candidate = max(previous, candidate)
        if Decimal(str(current_price)) > candidate:
            position.stop_price = candidate
            return {
                "status": "profit_protected",
                "decision": decision,
                "stop_price": str(position.stop_price),
                "exit_order": None,
            }
        # The protected stop has already been crossed: execute against bids
        # now rather than waiting for another scan cycle.
        order = broker.submit_market_sell(
            symbol, order_book, quantity=position.quantity,
            fee_rate=fee_rate, timestamp=timestamp,
        )
        return {
            "status": "exit_filled" if order.get("status") == "filled" else "exit_partially_filled",
            "decision": decision,
            "stop_price": str(candidate),
            "exit_order": order,
        }

    if action == "partial_exit":
        fraction = Decimal(str(decision.get("fraction", 0)))
        quantity = position.quantity * fraction
        if quantity <= 0 or fraction >= 1:
            return {"status": "invalid_partial_quantity", "decision": decision, "exit_order": None}
    elif action == "exit_all":
        quantity = position.quantity
    else:
        return {"status": "unsupported_action", "decision": decision, "exit_order": None}

    order = broker.submit_market_sell(
        symbol, order_book, quantity=quantity,
        fee_rate=fee_rate, timestamp=timestamp,
    )
    filled = Decimal(str(order.get("filled_quantity", "0")))
    if action == "partial_exit" and filled > 0:
        position_after = broker.positions.get(symbol)
        if position_after is not None:
            position_after.explosive_partial_taken = True
    status = "exit_filled" if order.get("status") == "filled" else "exit_partially_filled"
    return {"status": status, "decision": decision, "exit_order": order}
