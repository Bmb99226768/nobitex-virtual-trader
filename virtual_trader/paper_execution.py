"""Paper-only execution orchestration for the Nobitex scan cycle.

Risk is budgeted from initial virtual capital; orders are simulated against
current public order-book depth. No real exchange order API is imported here.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from virtual_trader.paper_broker import INITIAL_CAPITAL_TOMAN, PaperBroker
from virtual_trader.position_manager import (
    PositionManagerConfig, supervise_position, supervise_explosive_position,
)
from virtual_trader.risk import calculate_position_size
from virtual_trader.trailing_stop import initial_stop


@dataclass(frozen=True)
class PaperExecutionConfig:
    risk_percent: float = 2.0
    fee_rate: float = 0.0025
    entry_slippage_rate: float = 0.001
    exit_slippage_rate: float = 0.001
    max_spread_percent: float = 2.0
    position_allocation_fraction: float = 1 / 3
    stop_atr_multiple: float = 2.0
    support_buffer_atr: float = 0.25
    trailing_activation_atr: float = 2.0
    trailing_atr_multiple: float = 2.0
    structure_buffer_atr: float = 0.25
    minimum_net_room_percent: float = 4.0
    minimum_reward_risk_ratio: float = 1.5

    def __post_init__(self):
        if not 0 < self.risk_percent <= 2:
            raise ValueError("risk_percent must be in (0, 2] for the trial")
        for name in ("fee_rate", "entry_slippage_rate", "exit_slippage_rate"):
            value = float(getattr(self, name))
            if not 0 <= value < 0.1:
                raise ValueError(f"{name} must be in [0, 0.1)")
        if not 0 < self.position_allocation_fraction <= 1:
            raise ValueError("position_allocation_fraction must be in (0, 1]")


def _levels(book, side):
    values = (book or {}).get(side) or []
    return [(float(x["price_toman"]), float(x["quantity"])) for x in values]


def _recent_rows(analysis):
    frame = ((analysis or {}).get("timeframes") or {}).get("5m") or {}
    rows = frame.get("recent_candles") or []
    return [row for row in rows if isinstance(row, dict)]


def _support_and_swing(analysis):
    rows = _recent_rows(analysis)
    if len(rows) < 16:
        return None, None
    lows = [float(row["low"]) for row in rows if row.get("low") is not None]
    if len(lows) < 16:
        return None, None
    support = min(lows[-20:])
    # Most recent local pivot low among closed candles; fallback to recent 5-bar low.
    pivot = None
    start = max(1, len(rows) - 12)
    for i in range(len(rows) - 2, start - 1, -1):
        try:
            low = float(rows[i]["low"])
            if low <= float(rows[i - 1]["low"]) and low < float(rows[i + 1]["low"]):
                pivot = low
                break
        except (KeyError, TypeError, ValueError):
            continue
    swing = pivot if pivot is not None else min(lows[-5:])
    return support, swing


def _frame_values(analysis):
    frames = (analysis or {}).get("timeframes") or {}
    five = frames.get("5m") or {}
    atr = five.get("atr14")
    try:
        atr = float(atr)
    except (TypeError, ValueError):
        return None, None, None
    support, swing = _support_and_swing(analysis)
    if atr <= 0 or support is None or swing is None:
        return None, None, None
    return atr, support, swing



def assess_reward_room(
    analysis, entry_price, stop_price, *, fee_rate,
    entry_slippage_rate, exit_slippage_rate,
    minimum_net_room_percent=4.0, minimum_reward_risk_ratio=1.5,
):
    """Require realistic net upside to the nearest 4h ceiling before paper entry."""
    frames = (analysis or {}).get("timeframes") or {}
    candles = ((frames.get("4h") or {}).get("recent_candles") or [])
    rows = []
    for candle in candles:
        try:
            high = float(candle["high"])
            low = float(candle["low"])
            close = float(candle["close"])
            if min(high, low, close) > 0 and high >= max(low, close):
                rows.append({"high": high, "low": low, "close": close})
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if len(rows) < 16:
        return {"eligible": False, "reason": "تاریخچه معتبر ۴ساعته برای سنجش مقاومت کافی نیست"}

    entry = float(entry_price)
    stop = float(stop_price)
    if entry <= 0 or stop <= 0 or stop >= entry:
        return {"eligible": False, "reason": "قیمت ورود یا حد ضرر برای محاسبه نسبت سود به زیان معتبر نیست"}

    # Use confirmed local swing highs first; otherwise the prior 4h range high.
    pivot_highs = []
    for index in range(1, len(rows) - 1):
        high = rows[index]["high"]
        if high >= rows[index - 1]["high"] and high > rows[index + 1]["high"] and high > entry:
            pivot_highs.append(high)
    resistance = min(pivot_highs) if pivot_highs else None
    resistance_source = "pivot_4h"
    if resistance is None:
        prior_high = max(row["high"] for row in rows[:-1])
        if prior_high > entry:
            resistance = prior_high
            resistance_source = "prior_4h_range_high"
        else:
            # No ceiling above price is acceptable only after a completed 4h
            # candle has closed above the preceding 4h range.
            if rows[-1]["close"] > prior_high:
                return {
                    "eligible": True, "resistance": None,
                    "resistance_source": "confirmed_4h_breakout",
                    "net_room_percent": None, "reward_risk_ratio": None,
                    "reason": "قیمت بالای سقف قبلی ۴ساعته تثبیت شده؛ مقاومت بالاسر در داده اخیر دیده نمی‌شود",
                }
            return {"eligible": False, "reason": "مقاومت بالاسر یا شکست معتبر سقف ۴ساعته مشخص نیست"}

    gross_room = (resistance / entry - 1.0) * 100.0
    round_trip_cost = (
        float(fee_rate) + float(entry_slippage_rate)
        + float(fee_rate) + float(exit_slippage_rate)
    ) * 100.0
    net_room = gross_room - round_trip_cost
    net_risk = (entry - stop) / entry * 100.0 + round_trip_cost
    ratio = net_room / net_risk if net_risk > 0 else 0.0
    eligible = net_room >= float(minimum_net_room_percent) and ratio >= float(minimum_reward_risk_ratio)
    reason = (
        "فضای سود خالص تا مقاومت کافی است"
        if eligible else
        "فضای سود خالص تا مقاومت یا نسبت سود به زیان کافی نیست"
    )
    return {
        "eligible": eligible, "resistance": resistance,
        "resistance_source": resistance_source,
        "gross_room_percent": round(gross_room, 4),
        "estimated_round_trip_cost_percent": round(round_trip_cost, 4),
        "net_room_percent": round(net_room, 4),
        "net_risk_percent": round(net_risk, 4),
        "reward_risk_ratio": round(ratio, 4),
        "reason": reason,
    }


def execute_paper_cycle(
    broker: PaperBroker,
    scan_result: dict,
    *,
    timestamp: int,
    config: PaperExecutionConfig | None = None,
) -> dict:
    """Supervise open positions, then open eligible new paper positions.

    Each entry risks at most risk_percent of the original virtual capital.
    Position value is capped at one third of original capital, and no averaging
    down or pyramiding is permitted.
    """
    cfg = config or PaperExecutionConfig()
    if not isinstance(broker, PaperBroker):
        raise TypeError("broker must be a PaperBroker")
    rows = scan_result.get("results") or []
    by_symbol = {str(row.get("symbol", "")).upper(): row for row in rows}
    manager_config = PositionManagerConfig(
        initial_atr_multiple=cfg.stop_atr_multiple,
        support_buffer_atr=cfg.support_buffer_atr,
        activation_atr=cfg.trailing_activation_atr,
        trail_atr_multiple=cfg.trailing_atr_multiple,
        structure_buffer_atr=cfg.structure_buffer_atr,
        break_even_activation_r=1.0,
        break_even_exit_slippage_rate=cfg.exit_slippage_rate,
    )
    actions, errors = [], []
    orders_before = len(broker.orders)

    # Existing positions are always managed before considering new entries.
    for symbol in list(broker.positions):
        row = by_symbol.get(symbol)
        if not row:
            continue
        analysis, book = row.get("analysis") or {}, row.get("order_book") or {}
        atr, support, swing = _frame_values(analysis)
        if atr is None:
            actions.append({"symbol": symbol, "action": "manage_skipped",
                            "reason": "داده ATR یا حمایت معتبر نیست"})
            continue
        try:
            previous_stop = float(broker.positions[symbol].stop_price or 0)
            result = supervise_position(
                broker, symbol,
                current_price=float(row["price_toman"]),
                atr=atr, support_price=support, confirmed_swing_low=swing,
                order_book=book, fee_rate=cfg.fee_rate, timestamp=timestamp,
                config=manager_config,
            )
            action_record = {"symbol": symbol, "action": result["status"],
                             "previous_stop_price": previous_stop or None,
                             "stop_price": result.get("stop_price"),
                             "exit_order": result.get("exit_order")}
            if (result["status"] == "holding" and result.get("stop_price") is not None
                    and float(result["stop_price"]) > previous_stop > 0):
                action_record["stop_raised"] = True
            # Run the dedicated explosive exit policy only for positions
            # originally opened under that strategy.
            position = broker.positions.get(symbol)
            if position is not None and position.strategy == "explosive" and result["status"] == "holding":
                fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
                five_minute_return = (fast.get("windows") or {}).get("5m")
                try:
                    bid_value = sum(price * quantity for price, quantity in _levels(book, "bids")[:5])
                    ask_value = sum(price * quantity for price, quantity in _levels(book, "asks")[:5])
                    imbalance = bid_value / ask_value if ask_value > 0 else None
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    imbalance = None
                explosive_result = supervise_explosive_position(
                    broker, symbol, current_price=float(row["price_toman"]),
                    order_book=book, fee_rate=cfg.fee_rate, timestamp=timestamp,
                    return_5m_percent=five_minute_return,
                    orderbook_imbalance=imbalance,
                    below_micro_support=float(row["price_toman"]) < float(swing),
                    protective_atr=atr,
                )
                if explosive_result.get("exit_order") is not None:
                    action_record.update({
                        "action": "exit_submitted",
                        "exit_order": explosive_result["exit_order"],
                        "exit_decision": explosive_result.get("decision"),
                    })
                elif explosive_result.get("status") == "profit_protected":
                    action_record.update({
                        "action": "profit_protected",
                        "stop_price": explosive_result.get("stop_price"),
                        "exit_decision": explosive_result.get("decision"),
                    })
            actions.append(action_record)
        except Exception as exc:
            errors.append({"symbol": symbol, "stage": "position_management",
                           "error": type(exc).__name__})

    # Entries are processed in scan order; one position per symbol, max three.
    for row in rows:
        symbol = str(row.get("symbol", "")).upper()
        if not symbol or symbol in broker.positions:
            continue
        if len(broker.positions) >= broker.max_positions:
            break
        ordinary = row.get("ordinary_opportunity") or {}
        explosive = row.get("explosive_opportunity") or {}
        # Explosive momentum is watch/alert evidence only. It must never
        # bypass the ordinary strategy's full multi-timeframe BUY confirmation.
        if ordinary.get("stage") != "entry_candidate":
            if explosive.get("stage") == "explosive_entry_candidate":
                actions.append({
                    "symbol": symbol,
                    "action": "entry_blocked",
                    "reason": "موتور انفجاری به‌تنهایی مجوز خرید ندارد؛ تأیید نهایی استراتژی اصلی لازم است",
                    "ordinary_stage": ordinary.get("stage", "missing"),
                })
            continue
        analysis, book = row.get("analysis") or {}, row.get("order_book") or {}
        atr, support, _ = _frame_values(analysis)
        try:
            price = float(row["price_toman"])
            asks, bids = _levels(book, "asks"), _levels(book, "bids")
            spread = float(book.get("spread_percent"))
            if not asks or not bids or bids[0][0] >= asks[0][0]:
                raise ValueError("دفتر سفارش معتبر نیست")
            if spread < 0 or spread > cfg.max_spread_percent:
                raise ValueError("اسپرد از سقف مجاز بیشتر است")
            if atr is None:
                raise ValueError("داده ATR و حمایت کافی نیست")
            entry_reference = asks[0][0]
            stop = initial_stop(
                entry_price=entry_reference,
                support_price=support,
                atr=atr,
                atr_multiple=cfg.stop_atr_multiple,
                support_buffer_atr=cfg.support_buffer_atr,
            )
            reward_room = assess_reward_room(
                analysis, entry_reference, stop,
                fee_rate=cfg.fee_rate,
                entry_slippage_rate=cfg.entry_slippage_rate,
                exit_slippage_rate=cfg.exit_slippage_rate,
                minimum_net_room_percent=cfg.minimum_net_room_percent,
                minimum_reward_risk_ratio=cfg.minimum_reward_risk_ratio,
            )
            if not reward_room["eligible"]:
                actions.append({
                    "symbol": symbol, "action": "entry_blocked",
                    "reason": reward_room["reason"],
                    "reward_room": reward_room,
                })
                continue
            risk_budget = float(broker.initial_cash) * cfg.risk_percent / 100.0
            allocation_cap = min(
                float(broker.initial_cash) * cfg.position_allocation_fraction,
                float(broker.cash),
            )
            sizing = calculate_position_size(
                entry_price=entry_reference,
                stop_price=stop,
                risk_budget=risk_budget,
                max_position_value=allocation_cap,
                buy_fee_rate=cfg.fee_rate,
                sell_fee_rate=cfg.fee_rate,
                entry_slippage_rate=cfg.entry_slippage_rate,
                exit_slippage_rate=cfg.exit_slippage_rate,
            )
            if sizing.quantity <= 0 or sizing.notional <= 0:
                raise ValueError("حجم مجاز خرید صفر است")
            order = broker.submit_market_buy(
                symbol, book, budget_toman=sizing.notional,
                fee_rate=cfg.fee_rate, timestamp=timestamp,
            )
            position = broker.positions.get(symbol)
            if position is None:
                raise ValueError("کارگزار مجازی موقعیت ایجاد نکرد")
            # Re-anchor the initial stop to the actual simulated average fill.
            actual_stop = initial_stop(
                entry_price=float(position.average_entry_price),
                support_price=support, atr=atr,
                atr_multiple=cfg.stop_atr_multiple,
                support_buffer_atr=cfg.support_buffer_atr,
            )
            position.stop_price = Decimal(str(actual_stop))
            position.initial_stop_price = Decimal(str(actual_stop))
            position.strategy = "explosive" if explosive.get("stage") == "explosive_entry_candidate" else "ordinary"
            actions.append({
                "symbol": symbol, "action": "buy_" + order["status"],
                "quantity": order["filled_quantity"],
                "average_fill_price": order["average_fill_price"],
                "stop_price": str(position.stop_price),
                "risk_budget_toman": round(risk_budget, 2),
                "estimated_loss_toman": round(sizing.estimated_total_loss, 2),
                "position_value_toman": round(float(sizing.notional), 2),
                "reward_room": reward_room,
                "stop_diagnostics": {
                    "atr_5m": round(atr, 8),
                    "support_5m": round(support, 8),
                    "atr_stop_candidate": round(
                        entry_reference - atr * cfg.stop_atr_multiple, 8
                    ),
                    "support_stop_candidate": round(
                        support - atr * cfg.support_buffer_atr, 8
                    ),
                    "reference_stop_selected": round(stop, 8),
                    "reference_stop_distance_toman": round(
                        entry_reference - stop, 8
                    ),
                    "reference_stop_distance_percent": round(
                        (entry_reference - stop) / entry_reference * 100, 6
                    ),
                    "reference_stop_distance_atr": round(
                        (entry_reference - stop) / atr, 6
                    ),
                    "actual_fill_stop_price": str(position.stop_price),
                    "actual_fill_stop_distance_toman": round(
                        float(position.average_entry_price) - float(position.stop_price), 8
                    ),
                    "actual_fill_stop_distance_percent": round(
                        (float(position.average_entry_price) - float(position.stop_price))
                        / float(position.average_entry_price) * 100, 6
                    ),
                    "actual_fill_stop_distance_atr": round(
                        (float(position.average_entry_price) - float(position.stop_price))
                        / atr, 6
                    ),
                },
                "strategy": "explosive" if explosive.get("stage") == "explosive_entry_candidate" else "ordinary",
                "entry_stage": ordinary.get("stage"),
                "entry_score": ordinary.get("score"),
                "entry_reason": ordinary.get("reason") or ordinary.get("summary"),
            })
        except Exception as exc:
            errors.append({"symbol": symbol, "stage": "entry",
                           "error": type(exc).__name__,
                           "reason": str(exc)[:180]})

    return {
        "actions": actions,
        "errors": errors,
        "paper_orders_executed": len(broker.orders) - orders_before,
        "open_positions": len(broker.positions),
        "risk_percent_per_trade": cfg.risk_percent,
        "risk_budget_per_trade_toman": str(
            Decimal(str(broker.initial_cash)) * Decimal(str(cfg.risk_percent)) / Decimal("100")
        ),
        # Provisional simulation assumptions; verify against the account fee tier.
        "assumed_fee_rate_per_side": cfg.fee_rate,
        "assumed_entry_slippage_rate": cfg.entry_slippage_rate,
        "assumed_exit_slippage_rate": cfg.exit_slippage_rate,
        "max_position_allocation_fraction": cfg.position_allocation_fraction,
        "real_orders_enabled": False,
    }
