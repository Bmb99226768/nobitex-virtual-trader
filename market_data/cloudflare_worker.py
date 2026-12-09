"""Async public-data adapter for Cloudflare Python Workers.

This module uses the Workers Fetch API from inside an async handler. It has
no account, wallet, authentication, or order-placement functionality.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import urlencode

from market_data.nobitex_public import (
    API_BASE_URL,
    Candle,
    Market,
    MarketDataError,
    NobitexPublicMarketData,
    OrderBook,
)

AsyncTransport = Callable[
    [str, Mapping[str, str], float],
    Awaitable[Mapping[str, Any]],
]


async def cloudflare_fetch_transport(
    url: str,
    params: Mapping[str, str],
    timeout: float,
) -> Mapping[str, Any]:
    """Fetch JSON using the native Cloudflare Python Workers Fetch API.

    The timeout argument is retained for interface parity. Workers controls
    subrequest and invocation deadlines; this adapter does not create a
    blocking thread or attempt to emulate urllib timeouts.
    """
    del timeout
    try:
        from workers import fetch
    except ImportError as exc:
        raise MarketDataError(
            "Cloudflare Workers runtime is required for the default async transport; "
            "inject an async transport when running outside Workers."
        ) from exc

    query = urlencode(params)
    request_url = f"{url}?{query}" if query else url
    try:
        response = await fetch(
            request_url,
            method="GET",
            headers={"Accept": "application/json"},
            cache="no-store",
        )
        if not response.ok:
            raise MarketDataError(
                f"Nobitex public API returned HTTP {response.status}"
            )
        payload = await response.json()
    except MarketDataError:
        raise
    except Exception as exc:
        raise MarketDataError(
            f"Cloudflare Fetch request to Nobitex failed: {exc}"
        ) from exc

    if not isinstance(payload, Mapping):
        raise MarketDataError("Nobitex response must be a JSON object")
    return payload


class CloudflareNobitexPublicMarketData:
    """Async facade that reuses the validated, unit-normalized sync parsers."""

    def __init__(
        self,
        transport: AsyncTransport | None = None,
        *,
        timeout_seconds: float = 10.0,
        max_orderbook_age_ms: int = 15_000,
        clock=None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._transport = transport or cloudflare_fetch_transport
        self._timeout = float(timeout_seconds)
        self._max_book_age_ms = int(max_orderbook_age_ms)
        self._clock = clock

    async def _get(self, path: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        try:
            payload = await self._transport(
                f"{API_BASE_URL}{path}", params, self._timeout
            )
        except MarketDataError:
            raise
        except Exception as exc:
            raise MarketDataError(f"Nobitex async request failed: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise MarketDataError("API response is not an object")
        return payload

    def _parser(self, payload: Mapping[str, Any]) -> NobitexPublicMarketData:
        return NobitexPublicMarketData(
            transport=lambda _url, _params, _timeout: payload,
            timeout_seconds=self._timeout,
            max_orderbook_age_ms=self._max_book_age_ms,
            **({"clock": self._clock} if self._clock is not None else {}),
        )

    async def get_toman_markets(self) -> tuple[Market, ...]:
        payload = await self._get("/market/stats", {"dstCurrency": "rls"})
        return self._parser(payload).get_toman_markets()

    async def get_candles(
        self, symbol: str, resolution: str, count: int = 250
    ) -> tuple[Candle, ...]:
        # Validate arguments before making a network request.
        parser = self._parser({})
        normalized = parser._validate_symbol(symbol)
        from market_data.nobitex_public import SUPPORTED_RESOLUTIONS
        if resolution not in SUPPORTED_RESOLUTIONS:
            raise ValueError("Unsupported Nobitex candle resolution")
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 500:
            raise ValueError("count must be an integer between 1 and 500")
        now = int((self._clock() if self._clock else __import__("time").time()))
        payload = await self._get("/market/udf/history", {
            "symbol": normalized,
            "resolution": resolution,
            "to": str(now),
            "countback": str(count),
        })
        return self._parser(payload).get_candles(normalized, resolution, count)

    async def get_order_book(self, symbol: str) -> OrderBook:
        parser = self._parser({})
        normalized = parser._validate_symbol(symbol)
        payload = await self._get(f"/v3/orderbook/{normalized}", {})
        return self._parser(payload).get_order_book(normalized)
