"""Append-only D1 storage for closed Nobitex historical candles."""
from __future__ import annotations

import math
import re
from typing import Iterable, Mapping


class D1HistoryArchiveError(RuntimeError):
    """Raised when historical candle data cannot be safely archived."""


_ALLOWED_RESOLUTIONS = {"5", "15", "60", "240"}
_BATCH_SIZE = 100


def _validate_candle(symbol: str, resolution: str, candle: Mapping) -> dict:
    if not isinstance(symbol, str) or re.fullmatch(r"[A-Z0-9]+IRT", symbol) is None:
        raise D1HistoryArchiveError("Only uppercase Nobitex IRT symbols are supported")
    if resolution not in _ALLOWED_RESOLUTIONS:
        raise D1HistoryArchiveError("Unsupported archive resolution")
    if not isinstance(candle, Mapping):
        raise D1HistoryArchiveError("Each candle must be an object")
    if candle.get("is_closed") is False:
        raise D1HistoryArchiveError("Open candles cannot be archived")
    result = {}
    for key in ("time", "open", "high", "low", "close", "volume"):
        if isinstance(candle.get(key), bool):
            raise D1HistoryArchiveError(f"Invalid candle field: {key}")
        try:
            value = float(candle[key])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise D1HistoryArchiveError(f"Invalid candle field: {key}") from None
        if not math.isfinite(value):
            raise D1HistoryArchiveError(f"Non-finite candle field: {key}")
        if key == "time" and not value.is_integer():
            raise D1HistoryArchiveError("Candle timestamp must be an integer")
        result[key] = int(value) if key == "time" else format(value, ".15g")
    if result["time"] <= 0 or float(result["volume"]) < 0:
        raise D1HistoryArchiveError("Invalid candle timestamp or volume")
    prices = [float(result[k]) for k in ("open", "high", "low", "close")]
    if min(prices) <= 0 or prices[2] > min(prices[0], prices[3]) or prices[1] < max(prices[0], prices[3]) or prices[2] > prices[1]:
        raise D1HistoryArchiveError("Invalid OHLC relationship")
    return result


class D1HistoricalArchive:
    """Persist immutable closed candles; duplicate inserts are idempotent."""

    def __init__(self, database):
        if database is None:
            raise D1HistoryArchiveError("D1 binding is not configured")
        self.db = database

    async def store(self, symbol: str, resolution: str, candles: Iterable[Mapping],
                    *, inserted_at: int) -> dict:
        if not isinstance(inserted_at, int) or isinstance(inserted_at, bool) or inserted_at <= 0:
            raise D1HistoryArchiveError("inserted_at must be a positive Unix timestamp")
        normalized = {}
        for candle in candles:
            row = _validate_candle(symbol, resolution, candle)
            timestamp = row["time"]
            prior = normalized.get(timestamp)
            if prior is not None and prior != row:
                raise D1HistoryArchiveError("Conflicting duplicate candle in request")
            normalized[timestamp] = row

        ordered = [normalized[key] for key in sorted(normalized)]
        inserted_attempts = 0
        for offset in range(0, len(ordered), _BATCH_SIZE):
            statements = []
            for row in ordered[offset:offset + _BATCH_SIZE]:
                statements.append(self.db.prepare(
                    "INSERT OR IGNORE INTO historical_candles "
                    "(symbol, resolution, timestamp, open_toman, high_toman, "
                    "low_toman, close_toman, volume, inserted_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ).bind(
                    symbol, resolution, row["time"], row["open"], row["high"],
                    row["low"], row["close"], row["volume"], inserted_at,
                ))
            if statements:
                await self.db.batch(statements)
                inserted_attempts += len(statements)
        return {
            "symbol": symbol,
            "resolution": resolution,
            "received_unique": len(ordered),
            "insert_attempts": inserted_attempts,
        }

    async def read(self, symbol: str, resolution: str, *, start: int | None = None,
                   end: int | None = None, limit: int = 5000) -> list[dict]:
        # Reuse the same strict symbol/resolution validation without requiring a candle.
        if not isinstance(symbol, str) or re.fullmatch(r"[A-Z0-9]+IRT", symbol) is None:
            raise D1HistoryArchiveError("Only uppercase Nobitex IRT symbols are supported")
        if resolution not in _ALLOWED_RESOLUTIONS:
            raise D1HistoryArchiveError("Unsupported archive resolution")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10000:
            raise D1HistoryArchiveError("limit must be between 1 and 10000")
        clauses = ["symbol = ?", "resolution = ?"]
        params = [symbol, resolution]
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(int(start))
        if end is not None:
            clauses.append("timestamp <= ?")
            params.append(int(end))
        params.append(limit)
        statement = self.db.prepare(
            "SELECT timestamp AS time, open_toman AS open, high_toman AS high, "
            "low_toman AS low, close_toman AS close, volume "
            "FROM historical_candles WHERE " + " AND ".join(clauses) +
            " ORDER BY timestamp DESC LIMIT ?"
        ).bind(*params)
        result = await statement.all()
        rows = getattr(result, "results", None)
        if rows is None and isinstance(result, dict):
            rows = result.get("results", [])
        converted = []
        for row in rows or []:
            if hasattr(row, "to_py"):
                row = row.to_py()
            if not isinstance(row, dict):
                keys = getattr(row, "keys", None)
                if callable(keys):
                    row = {key: getattr(row, key) for key in keys()}
                else:
                    row = dict(row)
            converted.append({
                "time": int(row["time"]),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
            })
        return list(reversed(converted))
