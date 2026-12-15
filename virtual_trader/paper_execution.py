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


def _explosive_entry_gate(analysis, explosive):
    """Require independent short-term and higher-timeframe context for early entry."""
    reasons = []
    setup = (analysis or {}).get("setup") or {}
    context = setup.get("entry_context") or {}
    fast = (((analysis or {}).get("short_wave") or {}).get("fast_momentum") or {})
    if (explosive or {}).get("stage") != "explosive_entry_candidate":
        reasons.append("موتور موج انفجاری هنوز فرصت ورود را تأیید نکرده است")
    if setup.get("stage") != "momentum_alert":
        reasons.append("زمینه روند چندتایم‌فریمی به مرحله هشدار روند نرسیده است")
    for key, label in (
        ("five_minute_uptrend", "ساختار ۵ دقیقه‌ای صعودی نیست"),
        ("fifteen_minute_uptrend", "ساختار ۱۵ دقیقه‌ای صعودی نیست"),
        ("hourly_context_up", "زمینه یک‌ساعته صعودی نیست"),
        ("four_hour_not_downtrend", "روند ۴ ساعته نزولی است"),
        ("fast_impulse", "تداوم شتاب کوتاه‌مدت تأیید نشده است"),
        ("volume_demand_confirmed", "حجم و فشار تقاضا تأیید نشده است"),
    ):
        if context.get(key) is not True:
            reasons.append(label)
    if fast.get("early_impulse") is not True:
        reasons.append("موتور شتاب سریع، موج کوتاه‌مدت را تأیید نکرده است")
    if fast.get("volume_demand_confirmed") is not True:
        reasons.append("تأیید حجم/تقاضای موتور سریع برقرار نیست")
    return not reasons, reasons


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
            position_before = broker.positions.get(symbol)
            previous_stop = (
                str(position_before.stop_price)
                if position_before is not None and position_before.stop_price is not None
                else None
            )
            previous_trailing_active = bool(
                position_before.trailing_active if position_before is not None else False
            )
            realized_before = (
                position_before.realized_pnl_accumulated
                if position_before is not None else Decimal("0")
            )
            result = supervise_position(
                broker, symbol,
                current_price=float(row["price_toman"]),
                atr=atr, support_price=support, confirmed_swing_low=swing,
                order_book=book, fee_rate=cfg.fee_rate, timestamp=timestamp,
                config=manager_config,
            )
            new_stop = result.get("stop_price")
            stop_update = None
            if previous_stop is not None and new_stop is not None:
                old_value, new_value = float(previous_stop), float(new_stop)
                if new_value > old_value:
                    improvement_percent = (new_value - old_value) / old_value * 100
                    trailing_now = bool(
                        broker.positions.get(symbol).trailing_active
                        if broker.positions.get(symbol) is not None else False
                    )
                    stop_update = {
                        "previous_stop_price": previous_stop,
                        "new_stop_price": str(new_stop),
                        "improvement_percent": round(improvement_percent, 4),
                        "trailing_active": trailing_now,
                        "notify": improvement_percent >= 0.5 or (
                            trailing_now and not previous_trailing_active
                        ),
                    }
            action_record = {"symbol": symbol, "action": result["status"],
                             "stop_price": new_stop,
                             "previous_stop_price": previous_stop,
                             "stop_update": stop_update,
                             "exit_order": result.get("exit_order")}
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
                    exit_slippage_rate=cfg.exit_slippage_rate,
                )
                if explosive_result.get("exit_order") is not None:
                    action_record.update({
                        "action": "exit_submitted",
                        "exit_order": explosive_result["exit_order"],
                        "exit_decision": explosive_result.get("decision"),
                        "profit_lock_stop": explosive_result.get("profit_lock_stop"),
                    })
                elif explosive_result.get("status") == "profit_protected":
                    action_record.update({
                        "action": "profit_protected",
                        "stop_price": explosive_result.get("stop_price"),
                        "exit_decision": explosive_result.get("decision"),
                    })
            exit_order = action_record.get("exit_order") or {}
            if float(exit_order.get("filled_quantity") or 0) > 0:
                position_after = broker.positions.get(symbol)
                if position_after is not None:
                    realized_after = position_after.realized_pnl_accumulated
                elif broker.closed_trades and broker.closed_trades[-1].get("symbol") == symbol:
                    realized_after = Decimal(str(
                        broker.closed_trades[-1].get("realized_pnl_toman", "0")
                    ))
                else:
                    realized_after = realized_before
                action_record["realized_pnl_delta_toman"] = str(
                    realized_after - realized_before
                )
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
        analysis, book = row.get("analysis") or {}, row.get("order_book") or {}
        ordinary_ready = ordinary.get("stage") == "entry_candidate"
        explosive_ready, explosive_blocks = _explosive_entry_gate(analysis, explosive)
        if not ordinary_ready and not explosive_ready:
            setup_stage = ((analysis.get("setup") or {}).get("stage"))
            fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
            if (
                explosive.get("stage") == "explosive_entry_candidate"
                or setup_stage == "momentum_alert"
                or fast.get("early_impulse") is True
            ):
                actions.append({
                    "symbol": symbol,
                    "action": "entry_blocked",
                    "reason": "شرایط ورود کامل نبود؛ موقعیت باز نشد",
                    "ordinary_stage": ordinary.get("stage", "missing"),
                    "ordinary_reasons": ordinary.get("reasons") or [],
                    "ordinary_blocks": ordinary.get("blocks") or [],
                    "setup_stage": setup_stage,
                    "explosive_stage": explosive.get("stage", "missing"),
                    "explosive_gate_reasons": explosive_blocks,
                })
            continue
        entry_strategy = "explosive" if explosive_ready else "ordinary"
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
            position.strategy = entry_strategy
            actions.append({
                "symbol": symbol, "action": "buy_" + order["status"],
                "quantity": order["filled_quantity"],
                "average_fill_price": order["average_fill_price"],
                "stop_price": str(position.stop_price),
                "risk_budget_toman": round(risk_budget, 2),
                "estimated_loss_toman": round(sizing.estimated_total_loss, 2),
                "position_value_toman": round(float(sizing.notional), 2),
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
                "strategy": entry_strategy,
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
