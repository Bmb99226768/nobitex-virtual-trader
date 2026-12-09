"""Minimal read-only Cloudflare Worker smoke test for Nobitex public data."""
from __future__ import annotations

import json
from decimal import Decimal

from market_data.cloudflare_worker import CloudflareNobitexPublicMarketData
from market_data.nobitex_public import MarketDataError
from workers import Response, WorkerEntrypoint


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
        if request.method != "GET":
            return _json_response({"ok": False, "error": "method_not_allowed"}, 405)

        # request.url is absolute (scheme + host + path), not a bare path.
        url_without_query = request.url.split("?", 1)[0]
        url_tail = url_without_query.split("://", 1)[-1]
        path_tail = url_tail.partition("/")[2]
        path = ("/" + path_tail).rstrip("/") or "/"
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
