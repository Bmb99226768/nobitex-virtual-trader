"""Minimal read-only Cloudflare Worker smoke test for Nobitex public data."""
from __future__ import annotations

import hmac
import json
from decimal import Decimal

from runtime.state_bridge import StateBridgeError, read_persistent_state, write_persistent_state

from market_data.cloudflare_worker import CloudflareNobitexPublicMarketData
from market_data.nobitex_public import MarketDataError
from workers import Response, WorkerEntrypoint

from worker_utils import request_path


def _json_response(payload: dict, status: int = 200) -> Response:
    return Response(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        status=status,
        headers={"content-type": "application/json; charset=utf-8"},
    )


def _number(value: Decimal) -> str:
    return format(value, "f")


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        # Workers Request.url is absolute (scheme + host + path).
        path = request_path(request.url)

        if path in {"/internal/state", "/internal/state/"}:
            token = str(getattr(self.env, "INTERNAL_API_TOKEN", "") or "")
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
