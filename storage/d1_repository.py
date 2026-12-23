"""Cloudflare D1 repository for the paper-only broker.

The broker remains a deterministic domain object. This adapter persists its
portfolio, open positions, orders, fills and completed trades in D1. A version
guard makes each multi-table write atomic and rejects stale concurrent writers.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Any

from virtual_trader.paper_broker import PaperBroker


class D1RepositoryError(RuntimeError):
    """Raised when D1 persistence or optimistic concurrency fails."""


def _to_python(value: Any):
    converter = getattr(value, "to_py", None)
    if callable(converter):
        return converter()
    return value


def _mapping(value: Any) -> dict:
    value = _to_python(value)
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    keys = getattr(value, "keys", None)
    if callable(keys):
        return {key: _to_python(getattr(value, key)) for key in keys()}
    try:
        return dict(value)
    except Exception as exc:
        raise D1RepositoryError("D1 returned an unsupported row shape") from exc


def _rows(value: Any) -> list[dict]:
    value = _to_python(value)
    if isinstance(value, dict):
        raw = value.get("results", [])
    else:
        raw = getattr(value, "results", [])
    raw = _to_python(raw)
    if raw is None:
        return []
    return [_mapping(row) for row in raw]


def _stable_key(value: dict) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stable_trade_key(trade: dict) -> str:
    # Keep the identity independent of attribution fields added by later
    # migrations, so pre-migration closed trades remain deduplicated.
    def decimal_text(value):
        try:
            number = Decimal(str(value))
            return format(number.normalize(), "f") if number.is_finite() else "0"
        except (InvalidOperation, TypeError, ValueError):
            return "0"

    stable = {
        "symbol": str(trade.get("symbol") or "").upper(),
        "quantity": decimal_text(trade.get("quantity")),
        "gross_proceeds_toman": decimal_text(trade.get("gross_proceeds_toman")),
        "net_proceeds_toman": decimal_text(trade.get("net_proceeds_toman")),
        "allocated_entry_cost_toman": decimal_text(trade.get("allocated_entry_cost_toman")),
        "realized_pnl_toman": decimal_text(trade.get("realized_pnl_toman")),
        "exit_fees_toman": decimal_text(trade.get("exit_fees_toman")),
        "partial_exit_count": int(trade.get("partial_exit_count") or 0),
        "timestamp": int(trade.get("timestamp") or 0),
    }
    return _stable_key(stable)


def _legacy_default(value, fallback: str) -> str:
    if value is None or str(value) in {"", "0", "0.0"}:
        return fallback
    return str(value)


class D1PaperRepository:
    """Load/save a PaperBroker using a Cloudflare D1 binding (env.DB)."""

    def __init__(self, database):
        if database is None:
            raise D1RepositoryError("D1 binding is not configured")
        self.db = database
        self.version: int | None = None
        self._known_orders: dict[str, dict] = {}
        self._known_fill_keys: set[str] = set()
        self._known_trade_keys: set[str] = set()
        self._known_wave_states: dict[str, dict] = {}
        self._last_scanned_symbol: str | None = None

    async def _first(self, sql: str, *params):
        statement = self.db.prepare(sql)
        if params:
            statement = statement.bind(*params)
        return _mapping(await statement.first())

    async def _all(self, sql: str, *params):
        statement = self.db.prepare(sql)
        if params:
            statement = statement.bind(*params)
        return _rows(await statement.all())

    async def load(self) -> PaperBroker:
        portfolio = await self._first(
            "SELECT initial_cash_toman, cash_toman, max_open_positions, "
            "version, broker_sequence FROM portfolio WHERE id = 1"
        )
        if not portfolio:
            self.version = 0
            self._known_orders = {}
            self._known_fill_keys = set()
            self._known_trade_keys = set()
            self._known_wave_states = {}
            return PaperBroker()

        positions_rows = await self._all(
            "SELECT * FROM positions WHERE status IN ('open','closing') ORDER BY symbol"
        )
        orders_rows = await self._all("SELECT * FROM orders ORDER BY created_at, id")
        fills_rows = await self._all("SELECT * FROM fills ORDER BY id")
        trades_rows = await self._all("SELECT * FROM closed_trades ORDER BY id")

        positions = {}
        for row in positions_rows:
            symbol = row["symbol"]
            positions[symbol] = {
                "symbol": symbol,
                "quantity": row["quantity"],
                "average_entry_price": row["average_entry_price_toman"],
                "total_entry_cost": row["total_entry_cost_toman"],
                "opened_at": int(row["opened_at"]),
                "stop_price": row.get("stop_price_toman"),
                "initial_stop_price": row.get("initial_stop_price_toman") or row.get("stop_price_toman"),
                "high_watermark": row.get("high_watermark_toman"),
                "strategy": row.get("strategy") or "ordinary",
                "trailing_active": bool(row.get("trailing_active", 0)),
                "explosive_partial_taken": bool(row.get("explosive_partial_taken", 0)),
                "trade_quantity": _legacy_default(row.get("trade_quantity"), row["quantity"]),
                "trade_entry_cost": _legacy_default(row.get("trade_entry_cost_toman"), row["total_entry_cost_toman"]),
                "realized_pnl_accumulated": row.get("realized_pnl_accumulated_toman") or "0",
                "gross_exit_accumulated": row.get("gross_exit_accumulated_toman") or "0",
                "net_exit_accumulated": row.get("net_exit_accumulated_toman") or "0",
                "exit_fees_accumulated": row.get("exit_fees_accumulated_toman") or "0",
                "partial_exit_count": int(row.get("partial_exit_count", 0)),
                "stop_exit_triggered": bool(row.get("stop_exit_triggered", 0)),
            }

        orders = {}
        for row in orders_rows:
            orders[row["id"]] = {
                "id": row["id"], "symbol": row["symbol"], "side": row["side"],
                "type": row["order_type"], "quantity": row["requested_quantity"],
                "filled_quantity": row["filled_quantity"],
                "average_fill_price": row["average_fill_price_toman"],
                "fees_toman": row["fees_toman"], "status": row["status"],
                "created_at": int(row["created_at"]),
            }

        fills = []
        for row in fills_rows:
            fills.append({
                "order_id": row["order_id"], "symbol": row["symbol"],
                "side": row["side"], "quantity": row["quantity"],
                "price_toman": row["price_toman"],
                "notional_toman": row["notional_toman"],
                "fee_toman": row["fee_toman"],
                "slippage_percent": row.get("slippage_percent"),
                "timestamp": int(row["timestamp"]),
            })

        closed_trades = []
        for row in trades_rows:
            closed_trades.append({
                "symbol": row["symbol"], "quantity": row["quantity"],
                "strategy": row.get("strategy") or "legacy",
                "average_entry_price": row.get("average_entry_price_toman") or "0",
                "opened_at": int(row["opened_at"]) if row.get("opened_at") is not None else 0,
                "gross_proceeds_toman": row["gross_proceeds_toman"],
                "net_proceeds_toman": row["net_proceeds_toman"],
                "allocated_entry_cost_toman": row["allocated_entry_cost_toman"],
                "realized_pnl_toman": row["realized_pnl_toman"],
                "exit_fees_toman": row.get("exit_fees_toman") or "0",
                "partial_exit_count": int(row.get("partial_exit_count", 0)),
                "timestamp": int(row["closed_at"]),
            })

        snapshot = {
            "version": 1,
            "initial_cash": portfolio["initial_cash_toman"],
            "cash": portfolio["cash_toman"],
            "max_positions": int(portfolio["max_open_positions"]),
            "sequence": int(portfolio.get("broker_sequence", 0)),
            "positions": positions,
            "orders": orders,
            "fills": fills,
            "closed_trades": closed_trades,
        }
        self.version = int(portfolio["version"])
        self._known_orders = {key: dict(value) for key, value in orders.items()}
        self._known_fill_keys = {_stable_key(value) for value in fills}
        self._known_trade_keys = {_stable_trade_key(value) for value in closed_trades}
        try:
            return PaperBroker.restore(snapshot)
        except Exception as exc:
            raise D1RepositoryError("Persisted paper portfolio is invalid") from exc

    async def load_scan_cursor(self) -> str | None:
        row = await self._first(
            "SELECT last_scanned_symbol FROM scan_state WHERE id = 1"
        )
        self._last_scanned_symbol = row.get("last_scanned_symbol") if row else None
        return self._last_scanned_symbol

    async def load_wave_states(self) -> dict[str, dict]:
        rows = await self._all(
            "SELECT symbol, state_json FROM wave_states ORDER BY symbol"
        )
        states = {}
        for row in rows:
            try:
                value = json.loads(row["state_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise D1RepositoryError("Persisted wave state is invalid JSON") from exc
            if not isinstance(value, dict):
                raise D1RepositoryError("Persisted wave state must be a JSON object")
            states[row["symbol"]] = value
        self._known_wave_states = {key: dict(value) for key, value in states.items()}
        return states

    async def save(self, broker: PaperBroker, *, timestamp: int,
                   event_type: str = "paper_state_saved",
                   wave_states: dict[str, dict] | None = None,
                   last_scanned_symbol: str | None = None,
                   event_metadata: dict | None = None) -> int:
        if self.version is None:
            raise D1RepositoryError("Call load() before save()")
        expected_version = self.version
        next_version = expected_version + 1
        snapshot = broker.snapshot()
        positions = list(snapshot["positions"].values())
        orders = list(snapshot["orders"].values())
        fills = list(snapshot["fills"])
        trades = list(snapshot["closed_trades"])

        statements = []
        # A CHECK violation aborts the entire D1 batch if another invocation
        # has already changed the portfolio version.
        statements.append(self.db.prepare(
            "INSERT INTO write_guard (id, guard_value) "
            "VALUES (1, CASE WHEN COALESCE((SELECT version FROM portfolio WHERE id=1),0)=? "
            "THEN 1 ELSE 0 END) "
            "ON CONFLICT(id) DO UPDATE SET guard_value=excluded.guard_value"
        ).bind(expected_version))

        statements.append(self.db.prepare(
            "INSERT INTO portfolio "
            "(id, initial_cash_toman, cash_toman, max_open_positions, version, updated_at, broker_sequence) "
            "VALUES (1, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "initial_cash_toman=excluded.initial_cash_toman, "
            "cash_toman=excluded.cash_toman, "
            "max_open_positions=excluded.max_open_positions, "
            "version=excluded.version, updated_at=excluded.updated_at, "
            "broker_sequence=excluded.broker_sequence "
            "WHERE portfolio.version=?"
        ).bind(
            snapshot["initial_cash"], snapshot["cash"], snapshot["max_positions"],
            next_version, int(timestamp), snapshot["sequence"], expected_version,
        ))

        symbols_json = json.dumps([p["symbol"] for p in positions], separators=(",", ":"))
        statements.append(self.db.prepare(
            "DELETE FROM positions WHERE symbol NOT IN "
            "(SELECT value FROM json_each(?))"
        ).bind(symbols_json))

        for p in positions:
            statements.append(self.db.prepare(
                "INSERT INTO positions (symbol, quantity, average_entry_price_toman, "
                "total_entry_cost_toman, opened_at, stop_price_toman, high_watermark_toman, "
                "status, updated_at, trailing_active, explosive_partial_taken, trade_quantity, "
                "trade_entry_cost_toman, realized_pnl_accumulated_toman, "
                "gross_exit_accumulated_toman, net_exit_accumulated_toman, "
                "exit_fees_accumulated_toman, partial_exit_count, stop_exit_triggered, "
                "initial_stop_price_toman, strategy) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(symbol) DO UPDATE SET "
                "quantity=excluded.quantity, average_entry_price_toman=excluded.average_entry_price_toman, "
                "total_entry_cost_toman=excluded.total_entry_cost_toman, opened_at=excluded.opened_at, "
                "stop_price_toman=excluded.stop_price_toman, high_watermark_toman=excluded.high_watermark_toman, "
                "status='open', updated_at=excluded.updated_at, trailing_active=excluded.trailing_active, "
                "explosive_partial_taken=excluded.explosive_partial_taken, trade_quantity=excluded.trade_quantity, "
                "trade_entry_cost_toman=excluded.trade_entry_cost_toman, "
                "realized_pnl_accumulated_toman=excluded.realized_pnl_accumulated_toman, "
                "gross_exit_accumulated_toman=excluded.gross_exit_accumulated_toman, "
                "net_exit_accumulated_toman=excluded.net_exit_accumulated_toman, "
                "exit_fees_accumulated_toman=excluded.exit_fees_accumulated_toman, "
                "partial_exit_count=excluded.partial_exit_count, stop_exit_triggered=excluded.stop_exit_triggered, "
                "initial_stop_price_toman=excluded.initial_stop_price_toman, strategy=excluded.strategy"
            ).bind(
                p["symbol"], p["quantity"], p["average_entry_price"], p["total_entry_cost"],
                int(p["opened_at"]), p.get("stop_price"), p.get("high_watermark"),
                int(timestamp), int(bool(p.get("trailing_active"))),
                int(bool(p.get("explosive_partial_taken"))), p.get("trade_quantity", p["quantity"]),
                p.get("trade_entry_cost", p["total_entry_cost"]),
                p.get("realized_pnl_accumulated", "0"), p.get("gross_exit_accumulated", "0"),
                p.get("net_exit_accumulated", "0"), p.get("exit_fees_accumulated", "0"),
                int(p.get("partial_exit_count", 0)), int(bool(p.get("stop_exit_triggered"))),
                p.get("initial_stop_price"), p.get("strategy", "ordinary"),
            ))

        changed_orders = [
            order for order in orders
            if self._known_orders.get(order["id"]) != order
        ]
        for order in changed_orders:
            statements.append(self.db.prepare(
                "INSERT INTO orders (id, symbol, side, order_type, limit_price_toman, "
                "requested_quantity, filled_quantity, average_fill_price_toman, fees_toman, "
                "status, created_at, updated_at) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET filled_quantity=excluded.filled_quantity, "
                "average_fill_price_toman=excluded.average_fill_price_toman, fees_toman=excluded.fees_toman, "
                "status=excluded.status, updated_at=excluded.updated_at"
            ).bind(
                order["id"], order["symbol"], order["side"], order.get("type", "market"),
                order["quantity"], order["filled_quantity"], order["average_fill_price"],
                order["fees_toman"], order["status"], int(order["created_at"]), int(timestamp),
            ))

        new_fill_keys = set()
        for fill in fills:
            key = _stable_key(fill)
            if key in self._known_fill_keys:
                continue
            new_fill_keys.add(key)
            statements.append(self.db.prepare(
                "INSERT OR IGNORE INTO fills "
                "(order_id, symbol, side, quantity, price_toman, notional_toman, "
                "fee_toman, slippage_percent, timestamp, fill_key) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ).bind(
                fill["order_id"], fill["symbol"], fill["side"], fill["quantity"],
                fill["price_toman"], fill["notional_toman"], fill["fee_toman"],
                fill.get("slippage_percent"), int(fill["timestamp"]), key,
            ))

        new_trade_keys = set()
        for trade in trades:
            key = _stable_trade_key(trade)
            if key in self._known_trade_keys:
                continue
            new_trade_keys.add(key)
            statements.append(self.db.prepare(
                "INSERT OR IGNORE INTO closed_trades "
                "(symbol, quantity, gross_proceeds_toman, net_proceeds_toman, "
                "allocated_entry_cost_toman, realized_pnl_toman, opened_at, closed_at, "
                "exit_fees_toman, partial_exit_count, trade_key, strategy, average_entry_price_toman) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ).bind(
                trade["symbol"], trade["quantity"], trade["gross_proceeds_toman"],
                trade["net_proceeds_toman"], trade["allocated_entry_cost_toman"],
                trade["realized_pnl_toman"], int(trade.get("opened_at") or 0), int(trade["timestamp"]),
                trade.get("exit_fees_toman", "0"), int(trade.get("partial_exit_count", 0)), key,
                str(trade.get("strategy") or "legacy"), trade.get("average_entry_price", "0"),
            ))

        cursor_changed = False
        if last_scanned_symbol is not None:
            if (not isinstance(last_scanned_symbol, str)
                    or not last_scanned_symbol.endswith("IRT")
                    or not last_scanned_symbol[:-3].isalnum()):
                raise D1RepositoryError("Scan cursor must be a Nobitex IRT symbol")
            cursor_changed = last_scanned_symbol != self._last_scanned_symbol
            if cursor_changed:
                statements.append(self.db.prepare(
                    "INSERT INTO scan_state (id, last_scanned_symbol, updated_at) "
                    "VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                    "last_scanned_symbol=excluded.last_scanned_symbol, "
                    "updated_at=excluded.updated_at"
                ).bind(last_scanned_symbol, int(timestamp)))

        changed_wave_states = []
        for symbol, state in (wave_states or {}).items():
            if not isinstance(symbol, str) or not symbol.endswith("IRT") or not isinstance(state, dict):
                raise D1RepositoryError("Wave states must be IRT symbol-to-object mappings")
            if self._known_wave_states.get(symbol) != state:
                changed_wave_states.append((symbol, state))
        for symbol, state in changed_wave_states:
            statements.append(self.db.prepare(
                "INSERT INTO wave_states (symbol, state_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(symbol) DO UPDATE SET state_json=excluded.state_json, "
                "updated_at=excluded.updated_at"
            ).bind(
                symbol, json.dumps(state, ensure_ascii=False, separators=(",", ":")),
                int(timestamp),
            ))

        event_payload = {
            "version": next_version, "cash_toman": snapshot["cash"],
            "open_positions": len(positions), "orders": len(changed_orders),
            "new_fills": len(new_fill_keys), "new_closed_trades": len(new_trade_keys),
            "wave_states_updated": len(changed_wave_states),
            "scan_cursor_updated": cursor_changed,
        }
        if event_metadata:
            event_payload.update(event_metadata)
        statements.append(self.db.prepare(
            "INSERT INTO runtime_events (event_type, symbol, payload_json, created_at) "
            "VALUES (?, NULL, ?, ?)"
        ).bind(
            str(event_type), json.dumps(event_payload, separators=(",", ":")), int(timestamp),
        ))

        try:
            await self.db.batch(statements)
        except Exception as exc:
            raise D1RepositoryError(
                "D1 atomic save failed; portfolio version was not advanced"
            ) from exc
        self.version = next_version
        self._known_orders = {order["id"]: dict(order) for order in orders}
        self._known_fill_keys.update(new_fill_keys)
        self._known_trade_keys.update(new_trade_keys)
        for symbol, state in changed_wave_states:
            self._known_wave_states[symbol] = dict(state)
        if cursor_changed:
            self._last_scanned_symbol = last_scanned_symbol
        return self.version
