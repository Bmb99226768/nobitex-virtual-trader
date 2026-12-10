"""Position supervision that advances stops and simulates exits on order-book depth.

All trailing parameters are explicit inputs because final calibration is still
pending historical Nobitex backtesting. A stop trigger is not a guaranteed fill.
"""
from __future__ import annotations

from dataclasses import dataclass

from .trailing_stop import StopState, advance_trailing_stop, initial_stop


@dataclass(frozen=True)
class PositionManagerConfig:
    initial_atr_multiple: float
    support_buffer_atr: float
    activation_atr: float
    trail_atr_multiple: float
    structure_buffer_atr: float

    def __post_init__(self):
        values = (
            self.initial_atr_multiple, self.support_buffer_atr,
            self.activation_atr, self.trail_atr_multiple,
            self.structure_buffer_atr,
        )
        if any(v <= 0 for v in (self.initial_atr_multiple,
                                self.trail_atr_multiple)) or any(
            v < 0 for v in (self.support_buffer_atr, self.activation_atr,
                            self.structure_buffer_atr)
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
    state = StopState(
        entry_price=float(position.average_entry_price),
        stop_price=float(position.stop_price),
        high_watermark=float(position.high_watermark or position.average_entry_price),
        active=position.trailing_active,
        exit_triggered=False,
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
