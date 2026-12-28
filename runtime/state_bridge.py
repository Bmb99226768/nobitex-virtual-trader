"""Authenticated state bridge used by the GitHub Actions compute runner.

Only portfolio state is exchanged. The bridge never reads credentials from
Nobitex and never exposes any real-trading operation.
"""
from __future__ import annotations

from storage.d1_repository import D1PaperRepository, D1RepositoryError
from virtual_trader.paper_broker import PaperBroker


class StateBridgeError(RuntimeError):
    pass


def validate_state_payload(payload):
    if not isinstance(payload, dict):
        raise StateBridgeError("request body must be an object")
    required = {"expected_version", "timestamp", "broker_snapshot", "wave_states"}
    if not required.issubset(payload):
        raise StateBridgeError("request body is missing required fields")
    version = payload["expected_version"]
    timestamp = payload["timestamp"]
    event_type = payload.get("event_type", "github_actions_cycle")
    if event_type not in {"github_actions_cycle", "realtime_market_watch", "realtime_position_watch"}:
        raise StateBridgeError("unsupported state event type")
    event_metadata = payload.get("event_metadata", {})
    if not isinstance(event_metadata, dict):
        raise StateBridgeError("event_metadata must be an object")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise StateBridgeError("expected_version must be a non-negative integer")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool) or timestamp <= 0:
        raise StateBridgeError("timestamp must be a positive integer")
    if not isinstance(payload["broker_snapshot"], dict):
        raise StateBridgeError("broker_snapshot must be an object")
    if not isinstance(payload["wave_states"], dict):
        raise StateBridgeError("wave_states must be an object")
    cursor = payload.get("last_scanned_symbol")
    if cursor is not None and (
        not isinstance(cursor, str) or not cursor.endswith("IRT")
        or not cursor[:-3].isalnum()
    ):
        raise StateBridgeError("last_scanned_symbol must be a Nobitex IRT symbol")
    for symbol, state in payload["wave_states"].items():
        if (not isinstance(symbol, str) or not symbol.endswith("IRT")
                or not symbol[:-3].isalnum() or not isinstance(state, dict)):
            raise StateBridgeError("wave_states must contain IRT symbol/object pairs")
    return payload


async def read_persistent_state(database):
    repository = D1PaperRepository(database)
    broker = await repository.load()
    wave_states = await repository.load_wave_states()
    cursor = await repository.load_scan_cursor()
    return {
        "version": repository.version,
        "broker_snapshot": broker.snapshot(),
        "wave_states": wave_states,
        "last_scanned_symbol": cursor,
    }


async def write_persistent_state(database, payload):
    payload = validate_state_payload(payload)
    repository = D1PaperRepository(database)
    await repository.load()
    await repository.load_wave_states()
    await repository.load_scan_cursor()
    if repository.version != payload["expected_version"]:
        return {
            "saved": False,
            "conflict": True,
            "current_version": repository.version,
        }
    try:
        broker = PaperBroker.restore(payload["broker_snapshot"])
    except Exception as exc:
        raise StateBridgeError("broker_snapshot is invalid") from exc
    version = await repository.save(
        broker,
        timestamp=payload["timestamp"],
        event_type=payload.get("event_type", "github_actions_cycle"),
        wave_states=payload["wave_states"],
        last_scanned_symbol=payload.get("last_scanned_symbol"),
        event_metadata=payload.get("event_metadata"),
    )
    return {"saved": True, "conflict": False, "version": version}
