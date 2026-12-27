"""Pause-switch routing for realtime watch events."""
from __future__ import annotations

from runtime.control_state import read_trader_paused


async def market_watch_entry_paused(database, payload) -> bool:
    """Pause entry-triggering market watches, but never block exit-only position watches."""
    if not isinstance(payload, dict) or payload.get("type") != "market_watch":
        return False
    return await read_trader_paused(database)
