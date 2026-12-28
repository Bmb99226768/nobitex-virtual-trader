"""Minimal read-only Cloudflare Worker smoke test for Nobitex public data."""
from __future__ import annotations

import hmac
import json
import time
from decimal import Decimal

from runtime.state_bridge import StateBridgeError, read_persistent_state, write_persistent_state
from runtime.market_watch_handler import MarketWatchEventError, process_market_watch_event
from runtime.control_state import RuntimeControlError, read_trader_paused, set_trader_paused
from runtime.market_watch_pause import market_watch_entry_paused
from storage.d1_history_archive import D1HistoricalArchive, D1HistoryArchiveError
from urllib.parse import parse_qs, urlsplit

from market_data.cloudflare_worker import CloudflareNobitexPublicMarketData
from market_data.nobitex_public import MarketDataError
from workers import Response, WorkerEntrypoint, fetch

from worker_utils import request_path


def _json_response(payload: dict, status: int = 200) -> Response:
    return Response(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        status=status,
        headers={"content-type": "application/json; charset=utf-8"},
    )


def _number(value: Decimal) -> str:
    return format(value, "f")


async def _dispatch_paper_cycle(env, trigger: str) -> None:
    """Dispatch the paper-only GitHub Actions workflow; never trades on-exchange."""
    token = str(getattr(env, "GITHUB_ACTIONS_TOKEN", "") or "")
    if not token:
        raise RuntimeError("GITHUB_ACTIONS_TOKEN secret is not configured")

    url = (
        "https://api.github.com/repos/Bmb99226768/nobitex-virtual-trader/"
        "actions/workflows/virtual-trader-staging-cycle.yml/dispatches"
    )
    payload = {"ref": "main", "inputs": {"batch_size": "162"}}
    response = await fetch(
        url,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "NobitexVirtualTrader-Cloudflare/1.0",
        },
        body=json.dumps(payload, separators=(",", ":")),
    )
    if response.status != 204:
        try:
            detail = " ".join((await response.text()).split())[:300]
        except Exception:
            detail = "response body unavailable"
        detail = detail.replace(token, "[redacted]") if token else detail
        raise RuntimeError(
            f"GitHub workflow dispatch failed: HTTP {response.status}; {detail}"
        )
    print(f"GitHub paper cycle dispatched successfully; trigger={trigger}; batch_size=162")


async def _record_cron_event(database, event_type: str, payload: dict) -> bool:
    """Best-effort durable audit trail for scheduled Worker invocations."""
    if database is None:
        print("CRON_AUDIT_WRITE_SKIPPED: D1 binding is unavailable")
        return False
    try:
        await database.prepare(
            "INSERT INTO runtime_events (event_type, symbol, payload_json, created_at) "
            "VALUES (?, NULL, ?, ?)"
        ).bind(
            event_type,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            int(time.time()),
        ).run()
        return True
    except Exception as exc:
        print(f"CRON_AUDIT_WRITE_FAILED: {type(exc).__name__}")
        return False


class Default(WorkerEntrypoint):
    async def scheduled(self, controller, env, ctx):
        """Dispatch a paper-only cycle using the entrypoint's verified bindings."""
        # Scheduled handlers receive their bindings explicitly; use that
        # documented environment object rather than relying on entrypoint state.
        candidates = (("env", env), ("self.env", self.env), ("ctx", ctx))
        binding_status = {
            name: {
                "database": getattr(candidate, "DB", None) is not None,
                "github_token": bool(getattr(candidate, "GITHUB_ACTIONS_TOKEN", "")),
                "type": type(candidate).__name__,
            }
            for name, candidate in candidates
        }
        runtime_env = next(
            (
                candidate
                for _, candidate in candidates
                if getattr(candidate, "DB", None) is not None
                and bool(getattr(candidate, "GITHUB_ACTIONS_TOKEN", ""))
            ),
            env,
        )
        cron = str(getattr(controller, "cron", "unknown"))
        scheduled_time_ms = getattr(controller, "scheduledTime", None)
        audit = {"cron": cron, "scheduled_time_ms": scheduled_time_ms}
        database = getattr(runtime_env, "DB", None)
        github_token_present = bool(getattr(runtime_env, "GITHUB_ACTIONS_TOKEN", ""))
        print(
            "CRON_HANDLER_ENTERED: "
            f"database_binding={database is not None}; "
            f"github_token_binding={github_token_present}; "
            f"argument_bindings={binding_status}; "
            f"cron={cron}"
        )
        try:
            if await read_trader_paused(database):
                await _record_cron_event(database, "cron_paused", audit)
                print("CRON_SKIPPED: trader is paused; no scan was dispatched")
                return
        except RuntimeControlError as exc:
            print(f"CRON_PAUSE_CHECK_FAILED: {type(exc).__name__}; dispatch blocked")
            raise
        await _record_cron_event(database, "cron_started", audit)
        try:
            await _dispatch_paper_cycle(runtime_env, f"cron:{cron}")
            await _record_cron_event(database, "cron_dispatch_succeeded", audit)
            print("CRON_DISPATCH_COMPLETED")
        except Exception as exc:
            print(f"CRON_DISPATCH_FAILED: {type(exc).__name__}: {str(exc)[:300]}")
            await _record_cron_event(
                database,
                "cron_dispatch_failed",
                {**audit, "error_type": type(exc).__name__},
            )
            raise

    async def fetch(self, request):
        # Workers Request.url is absolute (scheme + host + path).
        path = request_path(request.url)

        if path in {"/internal/control", "/internal/control/"}:
            token = str(getattr(self.env, "INTERNAL_API_TOKEN_AZMAYESHI", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            database = getattr(self.env, "DB", None)
            if database is None:
                return _json_response({"ok": False, "error": "d1_not_configured"}, 503)
            try:
                if request.method == "GET":
                    paused = await read_trader_paused(database)
                    return _json_response({
                        "ok": True, "paused": paused,
                        "status": "paused" if paused else "running",
                    })
                if request.method == "POST":
                    payload = await request.json()
                    if not isinstance(payload, dict) or not isinstance(payload.get("paused"), bool):
                        return _json_response({"ok": False, "error": "paused_boolean_required"}, 400)
                    paused = await set_trader_paused(database, payload["paused"])
                    print(f"TRADER_CONTROL_UPDATED: paused={paused}")
                    return _json_response({
                        "ok": True, "paused": paused,
                        "status": "paused" if paused else "running",
                    })
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            except RuntimeControlError as exc:
                cause = exc.__cause__
                cause_type = type(cause).__name__ if cause is not None else "unknown"
                cause_detail = " ".join(str(cause).split())[:240] if cause is not None else ""
                print(
                    "RUNTIME_CONTROL_READ_FAILED: "
                    f"error={type(exc).__name__}; cause={cause_type}; detail={cause_detail}"
                )
                return _json_response({"ok": False, "error": "runtime_control_unavailable"}, 503)

        if path in {"/internal/stream-priorities", "/internal/stream-priorities/"}:
            if request.method != "GET":
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            token = str(getattr(self.env, "STREAM_INTERNAL_TOKEN", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            database = getattr(self.env, "DB", None)
            if database is None:
                return _json_response({"ok": False, "error": "d1_not_configured"}, 503)
            try:
                state = await read_persistent_state(database)
                snapshot = state.get("broker_snapshot") or {}
                symbols = sorted((snapshot.get("positions") or {}).keys())
                return _json_response({
                    "ok": True, "open_position_symbols": symbols,
                    "max_open_positions": snapshot.get("max_positions", 3),
                    "trading_enabled": False,
                })
            except Exception as exc:
                print(f"Stream priority read failed: {type(exc).__name__}")
                return _json_response({"ok": False, "error": "stream_priority_unavailable"}, 503)

        if path in {"/internal/market-watch", "/internal/market-watch/"}:
            if request.method != "POST":
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            token = str(getattr(self.env, "STREAM_INTERNAL_TOKEN", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            try:
                payload = await request.json()
                # position_watch is exit-only and must remain active even when
                # entries are paused; the handler independently forbids new entries.
                if await market_watch_entry_paused(getattr(self.env, "DB", None), payload):
                    return _json_response({
                        "ok": True, "paused": True, "processed": False,
                        "reason": "trader_paused", "paper_orders_executed": 0,
                    }, 423)
                result = await process_market_watch_event(self.env, payload)
                if result.get("reason") == "state_version_conflict":
                    return _json_response({"ok": False, **result}, 409)
                return _json_response({"ok": True, **result})
            except MarketWatchEventError as exc:
                return _json_response({"ok": False, "error": str(exc)}, 400)
            except RuntimeError as exc:
                cause = exc.__cause__
                cause_type = type(cause).__name__ if cause is not None else None
                detail = " ".join(str(exc).split())[:180]
                print(
                    "Realtime market-watch handler unavailable: "
                    f"error={type(exc).__name__}; cause={cause_type or 'none'}; detail={detail}"
                )
                return _json_response({
                    "ok": False,
                    "error": "market_watch_runtime_unavailable",
                    "error_type": type(exc).__name__,
                    "cause_type": cause_type,
                    "detail": detail,
                }, 503)
            except Exception as exc:
                print(f"Realtime market-watch processing failed: {type(exc).__name__}")
                return _json_response({"ok": False, "error": "market_watch_processing_failed"}, 502)

        if path in {"/internal/dispatch-test", "/internal/dispatch-test/"}:
            if request.method != "POST":
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            token = str(getattr(self.env, "INTERNAL_API_TOKEN_AZMAYESHI", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            try:
                await _dispatch_paper_cycle(self.env, "manual_test")
                return _json_response({
                    "ok": True,
                    "dispatched": True,
                    "workflow": "virtual-trader-cycle.yml",
                    "ref": "main",
                    "batch_size": 162,
                    "mode": "paper_only",
                    "trading_enabled": False,
                    "cron_enabled": False,
                }, 202)
            except RuntimeError as exc:
                # The dispatch helper redacts its GitHub credential before raising.
                print(f"Manual GitHub dispatch test failed: {exc}")
                return _json_response({
                    "ok": False,
                    "error": "github_dispatch_failed",
                    "detail": str(exc)[:400],
                }, 502)

        if path in {"/internal/cron-status", "/internal/cron-status/"}:
            if request.method != "GET":
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            token = str(getattr(self.env, "INTERNAL_API_TOKEN_AZMAYESHI", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            database = getattr(self.env, "DB", None)
            if database is None:
                return _json_response({"ok": False, "error": "d1_not_configured"}, 503)
            try:
                result = await database.prepare(
                    "SELECT event_type, payload_json, created_at FROM runtime_events "
                    "WHERE event_type LIKE 'cron_%' ORDER BY id DESC LIMIT 20"
                ).all()
                rows = getattr(result, "results", None)
                if rows is None and isinstance(result, dict):
                    rows = result.get("results", [])
                events = []
                for row in rows or []:
                    if hasattr(row, "to_py"):
                        row = row.to_py()
                    elif not isinstance(row, dict):
                        keys = getattr(row, "keys", None)
                        row = {key: getattr(row, key) for key in keys()} if callable(keys) else dict(row)
                    try:
                        payload = json.loads(row.get("payload_json") or "{}")
                    except (TypeError, ValueError):
                        payload = {"raw": str(row.get("payload_json", ""))[:300]}
                    events.append({
                        "event_type": row.get("event_type"),
                        "created_at": row.get("created_at"),
                        "payload": payload,
                    })
                return _json_response({
                    "ok": True,
                    "configured_cron": "*/15 * * * *",
                    "event_count": len(events),
                    "events": events,
                })
            except Exception:
                return _json_response({"ok": False, "error": "cron_status_read_failed"}, 500)

        if path in {"/internal/history", "/internal/history/"}:
            token = str(getattr(self.env, "INTERNAL_API_TOKEN_AZMAYESHI", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            database = getattr(self.env, "DB", None)
            if database is None:
                return _json_response({"ok": False, "error": "d1_not_configured"}, 503)
            try:
                archive = D1HistoricalArchive(database)
                if request.method == "POST":
                    payload = await request.json()
                    if not isinstance(payload, dict):
                        raise D1HistoryArchiveError("request body must be an object")
                    candles = payload.get("candles")
                    if not isinstance(candles, list) or len(candles) > 10:
                        raise D1HistoryArchiveError("candles must contain at most 10 rows")
                    result = await archive.store(
                        payload.get("symbol"), payload.get("resolution"), candles,
                        inserted_at=payload.get("inserted_at"),
                    )
                    return _json_response({"ok": True, **result})
                if request.method == "GET":
                    query = parse_qs(urlsplit(request.url).query)
                    symbol = (query.get("symbol") or [""])[0]
                    resolution = (query.get("resolution") or [""])[0]
                    start = (query.get("start") or [None])[0]
                    end = (query.get("end") or [None])[0]
                    limit = int((query.get("limit") or ["5000"])[0])
                    rows = await archive.read(
                        symbol, resolution,
                        start=int(start) if start is not None else None,
                        end=int(end) if end is not None else None,
                        limit=limit,
                    )
                    return _json_response({"ok": True, "candles": rows, "count": len(rows)})
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            except (D1HistoryArchiveError, TypeError, ValueError) as exc:
                return _json_response({"ok": False, "error": str(exc)}, 400)
            except Exception:
                return _json_response({"ok": False, "error": "history_archive_error"}, 500)

        if path in {"/internal/state", "/internal/state/"}:
            token = str(getattr(self.env, "INTERNAL_API_TOKEN_AZMAYESHI", "") or "")
            supplied = str(request.headers.get("Authorization", "") or "")
            expected = f"Bearer {token}" if token else ""
            if not token or not hmac.compare_digest(supplied, expected):
                return _json_response({"ok": False, "error": "unauthorized"}, 401)
            database = getattr(self.env, "DB", None)
            if database is None:
                return _json_response({"ok": False, "error": "d1_not_configured"}, 503)
            try:
                if request.method == "GET":
                    state = await read_persistent_state(database)
                    return _json_response({"ok": True, **state})
                if request.method == "POST":
                    payload = await request.json()
                    result = await write_persistent_state(database, payload)
                    status = 409 if result.get("conflict") else 200
                    return _json_response({"ok": not result.get("conflict"), **result}, status)
                return _json_response({"ok": False, "error": "method_not_allowed"}, 405)
            except StateBridgeError as exc:
                return _json_response({"ok": False, "error": str(exc)}, 400)
            except Exception:
                return _json_response({"ok": False, "error": "state_bridge_error"}, 500)

        if request.method != "GET":
            return _json_response({"ok": False, "error": "method_not_allowed"}, 405)

        if path not in {"/", "/smoke"}:
            return _json_response({"ok": False, "error": "not_found"}, 404)

        if path != "/smoke":
            return _json_response({
                "ok": True,
                "service": "nobitex-virtual-trader-smoke-test",
                "mode": "read_only",
                "trading_enabled": False,
            })

        try:
            client = CloudflareNobitexPublicMarketData()
            markets = await client.get_toman_markets()
            if not markets:
                raise MarketDataError("No eligible Toman markets were returned")

            # Use one eligible RLS/Toman market only; no user input is accepted.
            market = markets[0]
            candles = await client.get_candles(market.symbol, "5", count=3)
            book = await client.get_order_book(market.symbol)

            return _json_response({
                "ok": True,
                "mode": "read_only",
                "trading_enabled": False,
                "eligible_market_count": len(markets),
                "tested_market": {
                    "symbol": market.symbol,
                    "price_toman": _number(market.price_toman),
                    "day_change_percent": _number(market.day_change_percent),
                },
                "candles_5m_received": len(candles),
                "latest_candle_closed": candles[-1].is_closed if candles else None,
                "order_book": {
                    "bid_levels": len(book.bids),
                    "ask_levels": len(book.asks),
                    "spread_toman": _number(book.spread_toman),
                    "spread_percent": _number(book.spread_percent),
                },
            })
        except (MarketDataError, ValueError) as exc:
            return _json_response({
                "ok": False,
                "mode": "read_only",
                "trading_enabled": False,
                "error": str(exc),
            }, 502)
        except Exception:
            # Do not expose runtime internals in a public diagnostic response.
            return _json_response({
                "ok": False,
                "mode": "read_only",
                "trading_enabled": False,
                "error": "unexpected_worker_error",
            }, 500)
