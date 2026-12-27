"""Conservative, in-memory paper broker for Nobitex spot markets.

This module simulates fills from public order-book snapshots only. It never
connects to an account and contains no real order-placement functionality.
A durable repository adapter (e.g. Cloudflare D1) must persist snapshots/events
around each state transition before production scheduling is enabled.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, asdict
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


INITIAL_CAPITAL_TOMAN = Decimal("5000000")
MAX_OPEN_POSITIONS = 3


class BrokerError(ValueError):
    """Invalid paper-broker operation."""


def dec(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise BrokerError(f"Invalid {field}") from None
    if not result.is_finite():
        raise BrokerError(f"Non-finite {field}")
    return result


def rate(value: Any, field: str) -> Decimal:
    result = dec(value, field)
    if result < 0 or result >= 1:
        raise BrokerError(f"{field} must be in [0, 1)")
    return result


def _levels(book: Mapping[str, Any], side: str):
    raw = book.get(side)
    if not isinstance(raw, (list, tuple)) or not raw:
        raise BrokerError(f"Order book has no {side}")
    result = []
    for item in raw:
        if isinstance(item, Mapping):
            price = dec(item.get("price_toman"), f"{side} price")
            qty = dec(item.get("quantity"), f"{side} quantity")
        elif hasattr(item, "price_toman") and hasattr(item, "quantity"):
            price = dec(item.price_toman, f"{side} price")
            qty = dec(item.quantity, f"{side} quantity")
        else:
            price = dec(item[0], f"{side} price")
            qty = dec(item[1], f"{side} quantity")
        if price <= 0 or qty <= 0:
            raise BrokerError("Order-book levels must be positive")
        result.append((price, qty))
    expected = sorted(result, key=lambda x: x[0], reverse=(side == "bids"))
    if result != expected:
        raise BrokerError(f"{side} are not price sorted")
    return result


@dataclass
class Position:
    symbol: str
    quantity: Decimal
    average_entry_price: Decimal
    total_entry_cost: Decimal
    opened_at: int
    stop_price: Decimal | None = None
    high_watermark: Decimal | None = None
    trailing_active: bool = False
    explosive_partial_taken: bool = False
    trade_quantity: Decimal = Decimal("0")
    trade_entry_cost: Decimal = Decimal("0")
    realized_pnl_accumulated: Decimal = Decimal("0")
    gross_exit_accumulated: Decimal = Decimal("0")
    net_exit_accumulated: Decimal = Decimal("0")
    exit_fees_accumulated: Decimal = Decimal("0")
    partial_exit_count: int = 0
    stop_exit_triggered: bool = False
    initial_stop_price: Decimal | None = None
    strategy: str = "ordinary"
    partial_profit_taken: bool = False


class PaperBroker:
    """Spot-only broker. Mutations are deterministic and serializable."""

    def __init__(self, initial_cash=INITIAL_CAPITAL_TOMAN, max_positions=MAX_OPEN_POSITIONS):
        cash = dec(initial_cash, "initial_cash")
        if cash <= 0 or int(max_positions) != max_positions or not 1 <= int(max_positions) <= 3:
            raise BrokerError("Invalid portfolio configuration")
        self.initial_cash = cash
        self.cash = cash
        self.max_positions = int(max_positions)
        self.positions: dict[str, Position] = {}
        self.orders: dict[str, dict] = {}
        self.fills: list[dict] = []
        self.closed_trades: list[dict] = []
        self._sequence = 0

    def _order_id(self):
        self._sequence += 1
        return f"paper-{self._sequence:08d}"

    def _record_fill(self, order, qty, price, fee, timestamp):
        notional = qty * price
        fill = {
            "order_id": order["id"], "symbol": order["symbol"],
            "side": order["side"], "quantity": str(qty),
            "price_toman": str(price), "notional_toman": str(notional),
            "fee_toman": str(fee), "timestamp": int(timestamp),
        }
        self.fills.append(fill)
        order["filled_quantity"] = str(dec(order["filled_quantity"], "filled_quantity") + qty)
        order["average_fill_price"] = str(
            (dec(order["average_fill_price"], "average_fill_price") *
             (dec(order["filled_quantity"], "filled_quantity") - qty) + price * qty)
            / dec(order["filled_quantity"], "filled_quantity")
        )
        order["fees_toman"] = str(dec(order["fees_toman"], "fees_toman") + fee)
        remaining = dec(order["quantity"], "quantity") - dec(order["filled_quantity"], "filled_quantity")
        order["status"] = "filled" if remaining <= 0 else "partially_filled"
        return notional

    def submit_market_buy(self, symbol, book, *, budget_toman, fee_rate, timestamp):
        symbol = str(symbol).upper()
        budget, fee = dec(budget_toman, "budget_toman"), rate(fee_rate, "fee_rate")
        if not symbol.endswith("IRT") or budget <= 0:
            raise BrokerError("Only positive-budget IRT spot buys are supported")
        if symbol not in self.positions and len(self.positions) >= self.max_positions:
            raise BrokerError("Maximum simultaneous positions reached")
        if budget > self.cash:
            raise BrokerError("Insufficient virtual cash")
        asks = _levels(book, "asks")
        bids = _levels(book, "bids")
        if bids[0][0] >= asks[0][0]:
            raise BrokerError("Crossed order book")
        order = {"id": self._order_id(), "symbol": symbol, "side": "buy",
                 "type": "market", "quantity": "0", "filled_quantity": "0",
                 "average_fill_price": "0", "fees_toman": "0",
                 "status": "pending", "created_at": int(timestamp)}
        remaining_budget = min(budget, self.cash)
        target_quantity = budget / (asks[0][0] * (1 + fee))
        total_qty = Decimal("0")
        total_cost = Decimal("0")
        for price, available in asks:
            unit_cost = price * (1 + fee)
            qty = min(available, remaining_budget / unit_cost, target_quantity - total_qty)
            if qty <= 0:
                break
            notional = qty * price
            commission = notional * fee
            self.cash -= notional + commission
            total_qty += qty
            total_cost += notional + commission
            remaining_budget -= notional + commission
            self._record_fill(order, qty, price, commission, timestamp)
            if remaining_budget <= Decimal("0.00000001"):
                break
        if total_qty <= 0:
            raise BrokerError("No executable ask liquidity")
        order["quantity"] = str(target_quantity)
        order["status"] = (
            "filled" if total_qty >= target_quantity - Decimal("0.00000001")
            else "partially_filled"
        )
        self.orders[order["id"]] = order
        existing = self.positions.get(symbol)
        if existing:
            new_qty = existing.quantity + total_qty
            existing.average_entry_price = (existing.total_entry_cost + total_cost) / new_qty
            existing.quantity = new_qty
            existing.total_entry_cost += total_cost
            existing.trade_quantity += total_qty
            existing.trade_entry_cost += total_cost
        else:
            self.positions[symbol] = Position(
                symbol, total_qty, total_cost / total_qty, total_cost,
                int(timestamp), high_watermark=total_cost / total_qty,
                trade_quantity=total_qty, trade_entry_cost=total_cost,
            )
        return deepcopy(order)

    def submit_market_sell(self, symbol, book, *, quantity, fee_rate, timestamp):
        symbol = str(symbol).upper()
        qty_requested, fee = dec(quantity, "quantity"), rate(fee_rate, "fee_rate")
        position = self.positions.get(symbol)
        if position is None or qty_requested <= 0 or qty_requested > position.quantity:
            raise BrokerError("No position or invalid sell quantity")
        bids, asks = _levels(book, "bids"), _levels(book, "asks")
        if bids[0][0] >= asks[0][0]:
            raise BrokerError("Crossed order book")
        order = {"id": self._order_id(), "symbol": symbol, "side": "sell",
                 "type": "market", "quantity": str(qty_requested), "filled_quantity": "0",
                 "average_fill_price": "0", "fees_toman": "0",
                 "status": "pending", "created_at": int(timestamp)}
        remaining = qty_requested
        gross = Decimal("0")
        net = Decimal("0")
        sold = Decimal("0")
        for price, available in bids:
            part = min(available, remaining)
            if part <= 0:
                break
            notional = part * price
            commission = notional * fee
            proceeds = notional - commission
            self.cash += proceeds
            gross += notional
            net += proceeds
            sold += part
            remaining -= part
            self._record_fill(order, part, price, commission, timestamp)
            if remaining <= Decimal("0.00000001"):
                break
        if sold <= 0:
            raise BrokerError("No executable bid liquidity")
        order["status"] = "filled" if remaining <= Decimal("0.00000001") else "partially_filled"
        self.orders[order["id"]] = order
        cost_basis = position.total_entry_cost * (sold / position.quantity)
        realized = net - cost_basis
        position.quantity -= sold
        position.total_entry_cost -= cost_basis
        position.realized_pnl_accumulated += realized
        position.gross_exit_accumulated += gross
        position.net_exit_accumulated += net
        position.exit_fees_accumulated += gross - net
        position.partial_exit_count += 1
        if position.quantity <= Decimal("0.00000001"):
            self.positions.pop(symbol)
            self.closed_trades.append({
                "symbol": symbol,
                "strategy": position.strategy,
                "opened_at": int(position.opened_at),
                "average_entry_price": str(position.average_entry_price),
                "quantity": str(position.trade_quantity),
                "gross_proceeds_toman": str(position.gross_exit_accumulated),
                "net_proceeds_toman": str(position.net_exit_accumulated),
                "allocated_entry_cost_toman": str(position.trade_entry_cost),
                "exit_fees_toman": str(position.exit_fees_accumulated),
                "realized_pnl_toman": str(position.realized_pnl_accumulated),
                "partial_exit_count": max(0, position.partial_exit_count - 1),
                "timestamp": int(timestamp),
            })
        return deepcopy(order)

    def mark_to_market(self, prices: Mapping[str, Any]):
        unrealized = Decimal("0")
        for symbol, position in self.positions.items():
            if symbol not in prices:
                continue
            mark = dec(prices[symbol], f"{symbol} mark")
            if mark <= 0:
                raise BrokerError("Mark prices must be positive")
            unrealized += mark * position.quantity - position.total_entry_cost
        return {
            "cash_toman": str(self.cash),
            "open_positions": len(self.positions),
            "unrealized_pnl_toman": str(unrealized),
            "realized_pnl_toman": str(
                sum((dec(t["realized_pnl_toman"], "realized pnl")
                     for t in self.closed_trades), Decimal("0"))
                + sum((p.realized_pnl_accumulated for p in self.positions.values()),
                      Decimal("0"))
            ),
            "equity_toman": str(self.cash + sum(
                (dec(prices[s], "mark") * p.quantity for s, p in self.positions.items() if s in prices),
                Decimal("0"),
            )),
        }

    def snapshot(self):
        return {
            "version": 1, "initial_cash": str(self.initial_cash), "cash": str(self.cash),
            "max_positions": self.max_positions, "sequence": self._sequence,
            "positions": {s: {
                "symbol": p.symbol, "quantity": str(p.quantity),
                "average_entry_price": str(p.average_entry_price),
                "total_entry_cost": str(p.total_entry_cost), "opened_at": p.opened_at,
                "stop_price": str(p.stop_price) if p.stop_price is not None else None,
                "high_watermark": str(p.high_watermark) if p.high_watermark is not None else None,
                "trailing_active": p.trailing_active,
                "explosive_partial_taken": p.explosive_partial_taken,
                "trade_quantity": str(p.trade_quantity),
                "trade_entry_cost": str(p.trade_entry_cost),
                "realized_pnl_accumulated": str(p.realized_pnl_accumulated),
                "gross_exit_accumulated": str(p.gross_exit_accumulated),
                "net_exit_accumulated": str(p.net_exit_accumulated),
                "exit_fees_accumulated": str(p.exit_fees_accumulated),
                "partial_exit_count": p.partial_exit_count,
                "stop_exit_triggered": p.stop_exit_triggered,
                "initial_stop_price": str(p.initial_stop_price) if p.initial_stop_price is not None else None,
                "strategy": p.strategy,
                "partial_profit_taken": p.partial_profit_taken,
            } for s, p in self.positions.items()},
            "orders": deepcopy(self.orders), "fills": deepcopy(self.fills),
            "closed_trades": deepcopy(self.closed_trades),
        }

    @classmethod
    def restore(cls, snapshot):
        if not isinstance(snapshot, Mapping) or snapshot.get("version") != 1:
            raise BrokerError("Unsupported or invalid broker snapshot")
        broker = cls(snapshot["initial_cash"], snapshot["max_positions"])
        broker.cash = dec(snapshot["cash"], "cash")
        broker._sequence = int(snapshot.get("sequence", 0))
        broker.positions = {}
        for symbol, raw in snapshot.get("positions", {}).items():
            broker.positions[symbol] = Position(
                symbol, dec(raw["quantity"], "quantity"),
                dec(raw["average_entry_price"], "average entry"),
                dec(raw["total_entry_cost"], "entry cost"), int(raw["opened_at"]),
                dec(raw["stop_price"], "stop") if raw.get("stop_price") is not None else None,
                dec(raw["high_watermark"], "high watermark") if raw.get("high_watermark") is not None else None,
                bool(raw.get("trailing_active", False)),
                bool(raw.get("explosive_partial_taken", False)),
                dec(raw.get("trade_quantity", raw["quantity"]), "trade quantity"),
                dec(raw.get("trade_entry_cost", raw["total_entry_cost"]), "trade entry cost"),
                dec(raw.get("realized_pnl_accumulated", "0"), "realized pnl accumulated"),
                dec(raw.get("gross_exit_accumulated", "0"), "gross exit accumulated"),
                dec(raw.get("net_exit_accumulated", "0"), "net exit accumulated"),
                dec(raw.get("exit_fees_accumulated", "0"), "exit fees accumulated"),
                int(raw.get("partial_exit_count", 0)),
                bool(raw.get("stop_exit_triggered", False)),
                dec(raw.get("initial_stop_price"), "initial stop") if raw.get("initial_stop_price") is not None else (
                    dec(raw.get("stop_price"), "stop") if raw.get("stop_price") is not None else None
                ),
                str(raw.get("strategy", "ordinary")),
                bool(raw.get("partial_profit_taken", False)),
            )
        broker.orders = deepcopy(snapshot.get("orders", {}))
        broker.fills = deepcopy(snapshot.get("fills", []))
        broker.closed_trades = deepcopy(snapshot.get("closed_trades", []))
        return broker
