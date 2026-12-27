"""Paper-only execution orchestration for the Nobitex scan cycle.

Risk is budgeted from initial virtual capital; orders are simulated against
current public order-book depth. No real exchange order API is imported here.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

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
    explosive_max_spread_percent: float = 1.2
    explosive_minimum_locked_profit_percent: float = 2.5
    position_allocation_fraction: float = 1 / 3
    stop_atr_multiple: float = 2.0
    minimum_initial_stop_distance_percent: float = 3.5
    support_buffer_atr: float = 0.25
    trailing_activation_atr: float = 2.0
    trailing_atr_multiple: float = 2.0
    structure_buffer_atr: float = 0.25
    partial_profit_net_percent: float = 3.0
    partial_profit_fraction: float = 1 / 3
    swing_max_holding_days: float = 5.0

    def __post_init__(self):
        if not 0 < self.risk_percent <= 2:
            raise ValueError("risk_percent must be in (0, 2] for the trial")
        for name in ("fee_rate", "entry_slippage_rate", "exit_slippage_rate"):
            value = float(getattr(self, name))
            if not 0 <= value < 0.1:
                raise ValueError(f"{name} must be in [0, 0.1)")
        if not 0 < self.position_allocation_fraction <= 1:
            raise ValueError("position_allocation_fraction must be in (0, 1]")
        if not 0 < self.minimum_initial_stop_distance_percent < 50:
            raise ValueError("minimum_initial_stop_distance_percent must be in (0, 50)")
        if not 0 < self.explosive_max_spread_percent <= self.max_spread_percent:
            raise ValueError("explosive_max_spread_percent must be positive and no wider than max_spread_percent")
        if not 0 < self.explosive_minimum_locked_profit_percent <= 5:
            raise ValueError("explosive_minimum_locked_profit_percent must be in (0, 5]")
        if not 0 < self.partial_profit_net_percent <= 20:
            raise ValueError("partial_profit_net_percent must be in (0, 20]")
        if not 0 < self.partial_profit_fraction < 1:
            raise ValueError("partial_profit_fraction must be in (0, 1)")
        if not 0 < self.swing_max_holding_days <= 30:
            raise ValueError("swing_max_holding_days must be in (0, 30]")


def _levels(book, side):
    values = (book or {}).get(side) or []
    return [(float(x["price_toman"]), float(x["quantity"])) for x in values]


def _sell_vwap_for_quantity(book, quantity):
    """Return full-position executable bid VWAP; None means depth is incomplete."""
    try:
        remaining = Decimal(str(quantity))
        if remaining <= 0:
            return None
        notional = Decimal("0")
        for price, available in _levels(book, "bids"):
            level_price = Decimal(str(price))
            level_quantity = Decimal(str(available))
            if level_price <= 0 or level_quantity <= 0:
                return None
            filled = min(remaining, level_quantity)
            notional += filled * level_price
            remaining -= filled
            if remaining <= Decimal("0.00000001"):
                return notional / Decimal(str(quantity))
    except (ArithmeticError, InvalidOperation, TypeError, ValueError):
        return None
    return None


def _recent_rows(analysis, timeframe="5m"):
    frame = ((analysis or {}).get("timeframes") or {}).get(timeframe) or {}
    rows = frame.get("recent_candles") or []
    return [row for row in rows if isinstance(row, dict)]


def _support_and_swing(analysis, timeframe="5m"):
    rows = _recent_rows(analysis, timeframe)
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


def _enforce_minimum_initial_stop_distance(entry_price, stop_price, minimum_percent):
    """Keep the initial long stop at least the agreed percentage below entry."""
    entry, stop, minimum = map(float, (entry_price, stop_price, minimum_percent))
    floor_stop = entry * (1.0 - minimum / 100.0)
    return min(stop, floor_stop)


def _frame_values(analysis, timeframe="5m"):
    frames = (analysis or {}).get("timeframes") or {}
    five = frames.get(timeframe) or {}
    atr = five.get("atr14")
    try:
        atr = float(atr)
    except (TypeError, ValueError):
        return None, None, None
    support, swing = _support_and_swing(analysis, timeframe)
    if atr <= 0 or support is None or swing is None:
        return None, None, None
    return atr, support, swing


def _attach_realized_exit_pnl(action_record, broker, symbol, before_quantity,
                              before_entry_cost, before_realized_pnl):
    """Attach the net realized P&L attributable to this sell fill."""
    order = action_record.get("exit_order") or {}
    try:
        sold = Decimal(str(order.get("filled_quantity") or "0"))
        if sold <= 0 or before_quantity <= 0:
            return
        cost_basis = before_entry_cost * (sold / before_quantity)
        position = broker.positions.get(symbol)
        if position is not None:
            realized_after = position.realized_pnl_accumulated
        else:
            closed = next(
                (item for item in reversed(broker.closed_trades)
                 if item.get("symbol") == symbol),
                None,
            )
            if closed is None:
                return
            realized_after = Decimal(str(closed.get("realized_pnl_toman", "0")))
        realized_delta = realized_after - before_realized_pnl
        action_record["realized_pnl_toman"] = str(realized_delta)
        action_record["realized_pnl_percent"] = (
            str(realized_delta / cost_basis * Decimal("100"))
            if cost_basis > 0 else None
        )
        action_record["allocated_entry_cost_toman"] = str(cost_basis)
        action_record["exit_fees_toman"] = str(order.get("fees_toman") or "0")
        action_record["realized_pnl_cumulative_toman"] = str(realized_after)
    except (ArithmeticError, InvalidOperation, TypeError, ValueError):
        # Never invent a P&L figure when the fill/basis data is incomplete.
        return


def execute_paper_cycle(
    broker: PaperBroker,
    scan_result: dict,
    *,
    timestamp: int,
    config: PaperExecutionConfig | None = None,
    manage_symbols=None,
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
    managed_symbols = None if manage_symbols is None else {str(x).upper() for x in manage_symbols}
    for symbol in list(broker.positions):
        if managed_symbols is not None and symbol not in managed_symbols:
            continue
        row = by_symbol.get(symbol)
        if not row:
            failed = next((item for item in (scan_result.get("failures") or [])
                           if str(item.get("symbol", "")).upper() == symbol), None)
            reason = ("اسکن نماد ناموفق بود: " + str(failed.get("error_type", "unknown"))
                      if failed else "نماد در نتایج این چرخه وجود ندارد؛ حد ضرر بدون قیمت و دفتر سفارش تازه قابل اجرا نیست")
            errors.append({"symbol": symbol, "stage": "position_monitoring",
                           "error": "market_snapshot_unavailable",
                           "reason": reason})
            actions.append({"symbol": symbol, "action": "monitoring_unavailable",
                            "stop_price": str(broker.positions[symbol].stop_price)
                            if broker.positions[symbol].stop_price is not None else None,
                            "reason": reason})
            continue
        analysis, book = row.get("analysis") or {}, row.get("order_book") or {}
        held_position = broker.positions[symbol]
        management_timeframe = "4h" if held_position.strategy == "swing" else "5m"
        atr, support, swing = _frame_values(analysis, management_timeframe)
        # HARD STOP GUARD: evaluate the persisted stop on every successful
        # market snapshot BEFORE ATR/trailing calculations. A missing/bad ATR
        # or structure series must never postpone an already-crossed stop.
        position_before = broker.positions[symbol]
        existing_stop = position_before.stop_price
        current_price = float(row["price_toman"])
        executable_vwap = _sell_vwap_for_quantity(book, position_before.quantity)
        if existing_stop is not None and executable_vwap is None:
            reason = "عمق سفارش‌های خرید برای محاسبه قیمت فروش کل موقعیت کافی یا معتبر نیست"
            errors.append({"symbol": symbol, "stage": "position_monitoring",
                           "error": "insufficient_executable_bid_depth", "reason": reason})
            actions.append({
                "symbol": symbol, "action": "monitoring_unavailable",
                "stop_price": str(existing_stop), "last_trade_price": current_price,
                "reason": reason,
            })
            continue
        if existing_stop is not None and executable_vwap <= Decimal(str(existing_stop)):
            before_quantity = position_before.quantity
            before_entry_cost = position_before.total_entry_cost
            before_realized_pnl = position_before.realized_pnl_accumulated
            order = broker.submit_market_sell(
                symbol, book, quantity=position_before.quantity,
                fee_rate=cfg.fee_rate, timestamp=timestamp,
            )
            action_record = {
                "symbol": symbol, "action": "exit_submitted",
                "stop_price": str(existing_stop), "exit_order": order,
                "reason": "میانگین قیمت قابل‌اجرای فروش کل موقعیت به حد ضرر رسید؛ خروج با عمق واقعی سفارش‌های خرید اجرا شد",
                "stop_trigger_price": float(executable_vwap),
                "stop_trigger_source": "full_position_bid_vwap",
                "last_trade_price_at_trigger": current_price,
                "stop_guard": "hard_stop_before_atr",
            }
            _attach_realized_exit_pnl(
                action_record, broker, symbol, before_quantity,
                before_entry_cost, before_realized_pnl,
            )
            actions.append(action_record)
            continue

        # Swing positions have a hard maximum holding period. This is evaluated
        # after the hard-stop guard and uses executable bids, never last-trade
        # price, so a stale candle cannot postpone the time exit.
        if (held_position.strategy == "swing"
                and timestamp - int(held_position.opened_at) >= cfg.swing_max_holding_days * 86400):
            before_quantity = held_position.quantity
            before_entry_cost = held_position.total_entry_cost
            before_realized_pnl = held_position.realized_pnl_accumulated
            order = broker.submit_market_sell(
                symbol, book, quantity=held_position.quantity,
                fee_rate=cfg.fee_rate, timestamp=timestamp,
            )
            action_record = {
                "symbol": symbol, "action": "time_exit_submitted",
                "exit_order": order, "exit_reason": "swing_max_holding_period",
                "holding_days": round((timestamp - int(held_position.opened_at)) / 86400, 4),
                "maximum_holding_days": cfg.swing_max_holding_days,
                "reason": "حداکثر زمان نگهداری موتور چندروزه به پایان رسید؛ خروج با دفتر سفارش فعلی شبیه‌سازی شد",
            }
            _attach_realized_exit_pnl(
                action_record, broker, symbol, before_quantity,
                before_entry_cost, before_realized_pnl,
            )
            actions.append(action_record)
            continue

        # For ordinary and swing trades (never explosive trades), realize one
        # third only after the executable bid VWAP implies the configured NET
        # gain after exit fee and conservative slippage.
        if held_position.strategy != "explosive" and not held_position.partial_profit_taken:
            partial_quantity = held_position.quantity * Decimal(str(cfg.partial_profit_fraction))
            partial_vwap = _sell_vwap_for_quantity(book, partial_quantity)
            if partial_vwap is not None and held_position.average_entry_price > 0:
                estimated_net_return = (
                    partial_vwap * (Decimal("1") - Decimal(str(cfg.fee_rate)))
                    * (Decimal("1") - Decimal(str(cfg.exit_slippage_rate)))
                    / held_position.average_entry_price - Decimal("1")
                ) * Decimal("100")
                if estimated_net_return >= Decimal(str(cfg.partial_profit_net_percent)):
                    before_quantity = held_position.quantity
                    before_entry_cost = held_position.total_entry_cost
                    before_realized_pnl = held_position.realized_pnl_accumulated
                    order = broker.submit_market_sell(
                        symbol, book, quantity=partial_quantity,
                        fee_rate=cfg.fee_rate, timestamp=timestamp,
                    )
                    filled = Decimal(str(order.get("filled_quantity") or "0"))
                    if filled >= partial_quantity - Decimal("0.00000001"):
                        held_position.partial_profit_taken = True
                    action_record = {
                        "symbol": symbol,
                        "action": "partial_profit_submitted",
                        "exit_order": order,
                        "target_net_profit_percent": cfg.partial_profit_net_percent,
                        "estimated_net_profit_percent": round(float(estimated_net_return), 4),
                        "requested_fraction": cfg.partial_profit_fraction,
                        "partial_profit_taken": held_position.partial_profit_taken,
                        "reason": "یک‌سوم موقعیت پس از رسیدن سود خالص قابل‌اجرا به آستانه تعیین‌شده فروخته شد",
                    }
                    _attach_realized_exit_pnl(
                        action_record, broker, symbol, before_quantity,
                        before_entry_cost, before_realized_pnl,
                    )
                    actions.append(action_record)

        if atr is None:
            # Missing ATR/support must not disable the dedicated explosive
            # exit policy. It can still protect/realize a short-wave result
            # from live price, recent peak, 5m momentum and order-book demand.
            if held_position.strategy == "explosive":
                fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
                five_minute_return = (fast.get("windows") or {}).get("5m")
                try:
                    bid_value = sum(price * quantity for price, quantity in _levels(book, "bids")[:5])
                    ask_value = sum(price * quantity for price, quantity in _levels(book, "asks")[:5])
                    imbalance = bid_value / ask_value if ask_value > 0 else None
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    imbalance = None
                held_position.high_watermark = max(
                    held_position.high_watermark or held_position.average_entry_price,
                    Decimal(str(current_price)),
                )
                before_quantity = held_position.quantity
                before_entry_cost = held_position.total_entry_cost
                before_realized_pnl = held_position.realized_pnl_accumulated
                explosive_result = supervise_explosive_position(
                    broker, symbol, current_price=current_price,
                    order_book=book, fee_rate=cfg.fee_rate, timestamp=timestamp,
                    return_5m_percent=five_minute_return,
                    orderbook_imbalance=imbalance,
                    below_micro_support=False,
                    protective_atr=None,
                    minimum_locked_profit_percent=cfg.explosive_minimum_locked_profit_percent,
                    exit_slippage_rate=cfg.exit_slippage_rate,
                )
                action_record = {
                    "symbol": symbol,
                    "action": "exit_submitted" if explosive_result.get("exit_order") is not None
                              else ("profit_protected" if explosive_result.get("status") == "profit_protected"
                                    else "manage_skipped"),
                    "stop_price": explosive_result.get("stop_price", str(existing_stop) if existing_stop is not None else None),
                    "exit_order": explosive_result.get("exit_order"),
                    "exit_decision": explosive_result.get("decision"),
                    "reason": "ATR/support unavailable; explosive exit policy was still evaluated using live momentum and order-book data",
                }
                if action_record["action"] == "exit_submitted":
                    _attach_realized_exit_pnl(
                        action_record, broker, symbol, before_quantity,
                        before_entry_cost, before_realized_pnl,
                    )
                actions.append(action_record)
            else:
                # Preserve the resting stop when indicator data is unavailable.
                actions.append({
                    "symbol": symbol, "action": "manage_skipped",
                    "stop_price": str(existing_stop) if existing_stop is not None else None,
                    "reason": "داده ATR یا حمایت برای trailing معتبر نیست؛ حد ضرر قطعی در چرخه بعدی همچنان بررسی می‌شود",
                })
            continue
        try:
            position_before = broker.positions[symbol]
            before_quantity = position_before.quantity
            before_entry_cost = position_before.total_entry_cost
            before_realized_pnl = position_before.realized_pnl_accumulated
            active_manager_config = manager_config
            if held_position.strategy == "swing":
                active_manager_config = PositionManagerConfig(
                    initial_atr_multiple=2.5, support_buffer_atr=0.35,
                    activation_atr=2.5, trail_atr_multiple=2.5,
                    structure_buffer_atr=0.35,
                    break_even_activation_r=1.5,
                    break_even_exit_slippage_rate=cfg.exit_slippage_rate,
                )
            result = supervise_position(
                broker, symbol,
                current_price=float(row["price_toman"]),
                atr=atr, support_price=support, confirmed_swing_low=swing,
                order_book=book, fee_rate=cfg.fee_rate, timestamp=timestamp,
                config=active_manager_config,
            )
            action_record = {"symbol": symbol, "action": result["status"],
                             "stop_price": result.get("stop_price"),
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
                    minimum_locked_profit_percent=cfg.explosive_minimum_locked_profit_percent,
                    exit_slippage_rate=cfg.exit_slippage_rate,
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
            if action_record.get("action") == "exit_submitted":
                _attach_realized_exit_pnl(
                    action_record, broker, symbol, before_quantity,
                    before_entry_cost, before_realized_pnl,
                )
            actions.append(action_record)
        except Exception as exc:
            errors.append({"symbol": symbol, "stage": "position_management",
                           "error": type(exc).__name__})

    # Rank every eligible signal from BOTH independent engines before using
    # the shared three-position capacity. Scan order must never choose winners.
    candidates = []
    for index, row in enumerate(rows):
        symbol = str(row.get("symbol", "")).upper()
        if not symbol or symbol in broker.positions:
            continue
        explosive = row.get("explosive_opportunity") or {}
        swing = row.get("swing_opportunity") or {}
        if (explosive.get("stage") == "explosive_entry_candidate"
                and explosive.get("entry_authorized") is True
                and (row.get("analysis") or {}).get("status") == "ok"):
            candidates.append((min(100.0, 40.0 + float(explosive.get("score") or 0) * 10.0),
                               index, row, "explosive", cfg.explosive_max_spread_percent))
        if (swing.get("stage") == "swing_entry_candidate"
                and swing.get("entry_authorized") is True
                and (row.get("analysis") or {}).get("status") == "ok"):
            candidates.append((float(swing.get("score") or 0),
                               index, row, "swing", cfg.max_spread_percent))
    candidates.sort(key=lambda item: (-item[0], item[1], item[3]))
    chosen_symbols = set()
    capacity_blocked_symbols = set()
    for rank_score, _, row, entry_strategy, entry_spread_limit in candidates:
        symbol = str(row.get("symbol", "")).upper()
        if (symbol in chosen_symbols or symbol in broker.positions
                or symbol in capacity_blocked_symbols):
            continue
        if len(broker.positions) >= broker.max_positions:
            capacity_blocked_symbols.add(symbol)
            actions.append({
                "symbol": symbol,
                "action": "entry_blocked_capacity",
                "entry_engine": entry_strategy,
                "reason_code": "max_open_positions_reached",
                "reason": "فرصت ورود تأیید شد، اما سقف موقعیت‌های مجاز از قبل تکمیل بود؛ خرید مجازی انجام نشد",
                "open_position_count": len(broker.positions),
                "max_open_positions": broker.max_positions,
                "open_position_symbols": sorted(broker.positions.keys()),
                "entry_rank_score": round(rank_score, 2),
            })
            continue
        chosen_symbols.add(symbol)
        analysis, book = row.get("analysis") or {}, row.get("order_book") or {}
        timeframe = "4h" if entry_strategy == "swing" else "5m"
        atr, support, _ = _frame_values(analysis, timeframe)
        stop_multiple = 2.5 if entry_strategy == "swing" else cfg.stop_atr_multiple
        support_buffer = 0.35 if entry_strategy == "swing" else cfg.support_buffer_atr
        try:
            asks, bids = _levels(book, "asks"), _levels(book, "bids")
            spread = float(book.get("spread_percent"))
            if not asks or not bids or bids[0][0] >= asks[0][0]:
                raise ValueError("دفتر سفارش معتبر نیست")
            if spread < 0 or spread > entry_spread_limit:
                raise ValueError("اسپرد از سقف مجاز این موتور بیشتر است")
            if atr is None:
                raise ValueError("داده ATR و حمایت تایم‌فریم موتور کافی نیست")
            entry_reference = asks[0][0]
            stop = initial_stop(
                entry_price=entry_reference, support_price=support, atr=atr,
                atr_multiple=stop_multiple, support_buffer_atr=support_buffer,
            )
            stop = _enforce_minimum_initial_stop_distance(
                entry_reference, stop, cfg.minimum_initial_stop_distance_percent
            )
            risk_budget = float(broker.initial_cash) * cfg.risk_percent / 100.0
            cash_available = max(
                0.0, float(broker.cash) - max(1.0, abs(float(broker.cash)) * 1e-9)
            )
            allocation_cap = min(
                float(broker.initial_cash) * cfg.position_allocation_fraction,
                cash_available,
            )
            if allocation_cap <= 0:
                raise ValueError("وجه نقد آزاد برای خرید مجازی کافی نیست")
            sizing = calculate_position_size(
                entry_price=entry_reference, stop_price=stop,
                risk_budget=risk_budget, max_position_value=allocation_cap,
                buy_fee_rate=cfg.fee_rate, sell_fee_rate=cfg.fee_rate,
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
            actual_stop = initial_stop(
                entry_price=float(position.average_entry_price),
                support_price=support, atr=atr,
                atr_multiple=stop_multiple, support_buffer_atr=support_buffer,
            )
            actual_stop = _enforce_minimum_initial_stop_distance(
                float(position.average_entry_price), actual_stop,
                cfg.minimum_initial_stop_distance_percent,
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
                "strategy": entry_strategy, "entry_engine": entry_strategy,
                "entry_rank_score": round(rank_score, 2),
                "entry_timeframe": timeframe,
                "stop_diagnostics": {
                    "atr": round(atr, 8), "timeframe": timeframe,
                    "support": round(support, 8),
                    "atr_stop_candidate": round(entry_reference - atr * stop_multiple, 8),
                    "support_stop_candidate": round(support - atr * support_buffer, 8),
                    "reference_stop_selected": round(stop, 8),
                    "reference_stop_distance_percent": round(
                        (entry_reference - stop) / entry_reference * 100, 6
                    ),
                    "actual_fill_stop_price": str(position.stop_price),
                    "actual_fill_stop_distance_percent": round(
                        (float(position.average_entry_price) - float(position.stop_price))
                        / float(position.average_entry_price) * 100, 6
                    ),
                },
            })
        except Exception as exc:
            errors.append({"symbol": symbol, "stage": "entry",
                           "entry_engine": entry_strategy,
                           "rank_score": round(rank_score, 2),
                           "error": type(exc).__name__,
                           "reason": str(exc)[:180]})

    return {
        "actions": actions,
        "errors": errors,
        "paper_orders_executed": len(broker.orders) - orders_before,
        "open_positions": len(broker.positions),
        "entry_capacity_rejections": [
            item for item in actions
            if item.get("reason_code") == "max_open_positions_reached"
        ],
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
