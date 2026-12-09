"""Monotonic ATR/market-structure trailing-stop calculations for long positions."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class StopState:
    entry_price: float
    stop_price: float
    high_watermark: float
    active: bool = False
    exit_triggered: bool = False


def initial_stop(
    *,
    entry_price: float,
    support_price: float,
    atr: float,
    atr_multiple: float,
    support_buffer_atr: float,
) -> float:
    """Place the initial stop below support/volatility reference, never above entry."""
    entry, support, volatility = map(float, (entry_price, support_price, atr))
    multiple, buffer = map(float, (atr_multiple, support_buffer_atr))
    if not all(isfinite(x) for x in (entry, support, volatility, multiple, buffer)):
        raise ValueError("Inputs must be finite")
    if entry <= 0 or support <= 0 or volatility <= 0 or multiple <= 0 or buffer < 0:
        raise ValueError("Invalid entry, support, ATR, or multiplier")
    volatility_stop = entry - volatility * multiple
    structure_stop = support - volatility * buffer
    stop = max(volatility_stop, structure_stop)
    if stop <= 0 or stop >= entry:
        raise ValueError("No valid protective stop below entry; reject the setup")
    return stop


def advance_trailing_stop(
    state: StopState,
    *,
    current_price: float,
    atr: float,
    swing_low: float | None,
    activation_atr: float,
    trail_atr_multiple: float,
    structure_buffer_atr: float,
) -> StopState:
    """Update a long-position stop without confusing its trigger with execution.

    The returned stop_price is always the last valid resting stop. If market price
    reaches that stop, or a newly proposed trailing stop is already at/above the
    market, exit_triggered is latched True and the caller must start its exit
    workflow using executable order-book prices. This function never claims a fill.

    The caller must supply a confirmed closed-candle swing_low.
    """
    price, volatility = float(current_price), float(atr)
    activation, multiple, buffer = map(
        float, (activation_atr, trail_atr_multiple, structure_buffer_atr)
    )
    values = (
        price, volatility, activation, multiple, buffer, state.entry_price,
        state.stop_price, state.high_watermark,
    )
    if not all(isfinite(x) for x in values):
        raise ValueError("Inputs must be finite")
    if price <= 0 or volatility <= 0 or activation < 0 or multiple <= 0 or buffer < 0:
        raise ValueError("Invalid trailing-stop inputs")
    if state.entry_price <= 0 or state.stop_price <= 0 or state.high_watermark <= 0:
        raise ValueError("Invalid stop state")

    # Once triggered, the exit condition is latched. Do not silently re-arm it
    # because the market price later bounces.
    if state.exit_triggered:
        return state

    high = max(state.high_watermark, price)

    # The initial protective stop applies even before trailing activation.
    if price <= state.stop_price:
        return StopState(
            state.entry_price, state.stop_price, high, state.active, True
        )

    is_active = state.active or high >= state.entry_price + activation * volatility
    if not is_active:
        return StopState(state.entry_price, state.stop_price, high, False, False)

    candidates = [high - multiple * volatility]
    if swing_low is not None:
        low = float(swing_low)
        if not isfinite(low) or low <= 0:
            raise ValueError("swing_low must be positive and finite")
        candidates.append(low - buffer * volatility)

    proposed = max(candidates)
    new_stop = max(state.stop_price, proposed)

    # A stop at/above the current market is not a valid resting trigger.
    # Preserve the last valid stop and signal the execution layer instead.
    if new_stop >= price:
        return StopState(state.entry_price, state.stop_price, high, True, True)

    return StopState(state.entry_price, new_stop, high, True, False)
