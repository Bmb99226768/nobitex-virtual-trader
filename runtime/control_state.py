"""Durable, reversible runtime pause switch stored in the existing D1 audit table."""
from __future__ import annotations

import asyncio
import json
import time


class RuntimeControlError(RuntimeError):
    pass


# Coalesce high-frequency market-watch checks. This isolate-local cache is
# deliberately short-lived so another isolate's pause change is observed soon.
_PAUSE_CACHE_TTL_SECONDS = 2.0
_pause_cache_value: bool | None = None
_pause_cache_expires_at = 0.0
_pause_read_task: asyncio.Task | None = None
_pause_read_task_generation: int | None = None
_pause_cache_generation = 0


async def _read_pause_state_from_d1(database) -> bool:
    row = await database.prepare(
        "SELECT payload_json FROM runtime_events "
        "WHERE event_type = 'trader_pause_state' ORDER BY id DESC LIMIT 1"
    ).first()
    if row is None:
        return False
    if hasattr(row, "to_py"):
        row = row.to_py()
    elif not isinstance(row, dict):
        keys = getattr(row, "keys", None)
        row = {key: getattr(row, key) for key in keys()} if callable(keys) else dict(row)
    payload = json.loads(row.get("payload_json") or "{}")
    if not isinstance(payload, dict) or not isinstance(payload.get("paused"), bool):
        raise ValueError("invalid pause state")
    return payload["paused"]


async def read_trader_paused(database) -> bool:
    global _pause_cache_value, _pause_cache_expires_at
    global _pause_read_task, _pause_read_task_generation
    if database is None:
        raise RuntimeControlError("D1 binding is not configured")

    generation = _pause_cache_generation
    now = time.monotonic()
    if _pause_cache_value is not None and now < _pause_cache_expires_at:
        return _pause_cache_value

    try:
        task = _pause_read_task
        # Never let a caller that started after an invalidation join a query
        # that began before it; that query may contain the old durable value.
        if task is None or _pause_read_task_generation != generation:
            task = asyncio.create_task(_read_pause_state_from_d1(database))
            _pause_read_task = task
            _pause_read_task_generation = generation
        value = await asyncio.shield(task)
        if generation == _pause_cache_generation:
            _pause_cache_value = value
            _pause_cache_expires_at = time.monotonic() + _PAUSE_CACHE_TTL_SECONDS
        return value
    except RuntimeControlError:
        raise
    except Exception as exc:
        raise RuntimeControlError("could not read durable pause state") from exc
    finally:
        # An older caller must not clear a newer generation's in-flight task.
        if _pause_read_task is task and task.done():
            _pause_read_task = None
            _pause_read_task_generation = None


def _invalidate_pause_cache() -> None:
    global _pause_cache_value, _pause_cache_expires_at, _pause_cache_generation
    _pause_cache_generation += 1
    _pause_cache_value = None
    _pause_cache_expires_at = 0.0


async def set_trader_paused(database, paused: bool, *, source: str = "internal_api") -> bool:
    if database is None:
        raise RuntimeControlError("D1 binding is not configured")
    if not isinstance(paused, bool):
        raise RuntimeControlError("paused must be a boolean")
    payload = json.dumps(
        {"paused": paused, "source": str(source)[:40]},
        ensure_ascii=False, separators=(",", ":"),
    )
    try:
        await database.prepare(
            "INSERT INTO runtime_events (event_type, symbol, payload_json, created_at) "
            "VALUES ('trader_pause_state', NULL, ?, ?)"
        ).bind(payload, int(time.time())).run()
        _invalidate_pause_cache()
        return paused
    except Exception as exc:
        raise RuntimeControlError("could not persist pause state") from exc
