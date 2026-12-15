"""Durable, reversible runtime pause switch stored in the existing D1 audit table."""
from __future__ import annotations

import json
import time


class RuntimeControlError(RuntimeError):
    pass


async def read_trader_paused(database) -> bool:
    if database is None:
        raise RuntimeControlError("D1 binding is not configured")
    try:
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
    except RuntimeControlError:
        raise
    except Exception as exc:
        raise RuntimeControlError("could not read durable pause state") from exc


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
        return paused
    except Exception as exc:
        raise RuntimeControlError("could not persist pause state") from exc
