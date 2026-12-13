"""Read-only Nobitex public market-data adapter.

All monetary prices are normalized to Toman at this boundary. No account,
wallet, authentication, or order-placement endpoints exist in this module.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping
from urllib.parse import urlencode


API_BASE_URL = "https://apiv2.nobitex.ir"
SUPPORTED_RESOLUTIONS = frozenset({"1", "5", "15", "30", "60", "180", "240", "360", "720", "D", "1D", "2D", "3D"})
MIN_MARKET_PRICE_TOMAN = Decimal("1000")
MAX_MARKET_PRICE_TOMAN = Decimal("500000")
RIALS_PER_TOMAN = Decimal("10")


class MarketDataError(RuntimeError):
    """Raised when public market data is unavailable or invalid."""


@dataclass(frozen=True)
class Market:
    symbol: str
    price_toman: Decimal
    day_change_percent: Decimal
    volume_source: Decimal
    volume_quote_toman: Decimal
    is_closed: bool


@dataclass(frozen=True)
class Candle:
    timestamp: int
    open_toman: Decimal
    high_toman: Decimal
    low_toman: Decimal
    close_toman: Decimal
    volume: Decimal
    is_closed: bool


@dataclass(frozen=True)
class OrderBookLevel:
    price_toman: Decimal
    quantity: Decimal


@dataclass(frozen=True)
class OrderBook:
    symbol: str
    last_update_ms: int
    last_trade_price_toman: Decimal
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    spread_toman: Decimal
    spread_percent: Decimal


Transport = Callable[[str, Mapping[str, str], float], Mapping[str, Any]]


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise MarketDataError(f"Invalid numeric field: {field}") from None
    if not result.is_finite():
        raise MarketDataError(f"Non-finite numeric field: {field}")
    return result


def _positive(value: Any, field: str) -> Decimal:
    result = _decimal(value, field)
    if result <= 0:
        raise MarketDataError(f"Expected positive value: {field}")
    return result


def _is_closed(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "closed"}
    return False


def _default_transport(url: str, params: Mapping[str, str], timeout: float) -> Mapping[str, Any]:
    # Keep blocking urllib imports lazy so Cloudflare Workers can import the
    # shared parser without loading the synchronous network transport.
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen

    query = urlencode(params)
    request = Request(
        f"{url}?{query}" if query else url,
        headers={"Accept": "application/json", "User-Agent": "NobitexVirtualTrader/0.1"},
        method="GET",
    )
    payload = None
    last_error: Exception | None = None
    # Public market stats occasionally stall. Retry transient network failures
    # once with a longer default timeout; never retry malformed responses or
    # permanent HTTP client errors.
    for attempt in range(2):
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = response.read()
            break
        except HTTPError as exc:
            last_error = exc
            if exc.code not in {408, 425, 429, 500, 502, 503, 504} or attempt == 1:
                raise MarketDataError(f"Nobitex public API request failed: {exc}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == 1:
                raise MarketDataError(f"Nobitex public API request failed: {exc}") from exc
        time.sleep(1.0)
    if payload is None:
        raise MarketDataError(f"Nobitex public API request failed: {last_error}")
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MarketDataError("Nobitex returned invalid JSON") from exc
    if not isinstance(decoded, dict):
        raise MarketDataError("Nobitex response must be a JSON object")
    return decoded


class NobitexPublicMarketData:
    """Small, injectable client for public Nobitex RLS market data."""

    def __init__(
        self,
        transport: Transport | None = None,
        *,
        timeout_seconds: float = 20.0,
        max_orderbook_age_ms: int = 15_000,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_orderbook_age_ms <= 0:
            raise ValueError("max_orderbook_age_ms must be positive")
        self._transport = transport or _default_transport
        self._timeout = float(timeout_seconds)
        self._max_book_age_ms = int(max_orderbook_age_ms)
        self._clock = clock

    def _get(self, path: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        payload = self._transport(f"{API_BASE_URL}{path}", params, self._timeout)
        if not isinstance(payload, Mapping):
            raise MarketDataError("API response is not an object")
        return payload

    def get_toman_markets(self) -> tuple[Market, ...]:
        payload = self._get("/market/stats", {"dstCurrency": "rls"})
        if payload.get("status") != "ok" or not isinstance(payload.get("stats"), dict):
            raise MarketDataError("Invalid market-stats response")

        markets: list[Market] = []
        for market_key, raw in payload["stats"].items():
            if not isinstance(market_key, str) or not market_key.lower().endswith("-rls"):
                continue
            if not isinstance(raw, dict):
                continue
            base = market_key[:-4].strip().upper()
            if not base or not base.isalnum():
                continue
            try:
                price = _positive(raw.get("latest"), f"{market_key}.latest") / RIALS_PER_TOMAN
                if not (MIN_MARKET_PRICE_TOMAN < price < MAX_MARKET_PRICE_TOMAN):
                    continue
                change = _decimal(raw.get("dayChange", "0"), f"{market_key}.dayChange")
                source_volume = _decimal(raw.get("volumeSrc", "0"), f"{market_key}.volumeSrc")
                quote_volume = _decimal(raw.get("volumeDst", "0"), f"{market_key}.volumeDst") / RIALS_PER_TOMAN
                if source_volume < 0 or quote_volume < 0:
                    continue
            except MarketDataError:
                continue
            markets.append(Market(
                symbol=f"{base}IRT",
                price_toman=price,
                day_change_percent=change,
                volume_source=source_volume,
                volume_quote_toman=quote_volume,
                is_closed=_is_closed(raw.get("isClosed", False)),
            ))
        return tuple(sorted(markets, key=lambda item: item.symbol))

    def get_candles(
        self, symbol: str, resolution: str, count: int = 250, *,
        to_timestamp: int | None = None, page: int = 1,
    ) -> tuple[Candle, ...]:
        normalized_symbol = self._validate_symbol(symbol)
        if resolution not in SUPPORTED_RESOLUTIONS:
            raise ValueError("Unsupported Nobitex candle resolution")
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 500:
            raise ValueError("count must be an integer between 1 and 500")
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise ValueError("page must be a positive integer")

        if to_timestamp is None:
            page_end = int(self._clock())
        else:
            if not isinstance(to_timestamp, int) or isinstance(to_timestamp, bool) or to_timestamp <= 0:
                raise ValueError("to_timestamp must be a positive integer Unix timestamp")
            page_end = to_timestamp

        payload = self._get("/market/udf/history", {
            "symbol": normalized_symbol,
            "resolution": resolution,
            "to": str(page_end),
            "countback": str(count),
            "page": str(page),
        })
        status = payload.get("s")
        if status == "no_data":
            return ()
        if status != "ok":
            raise MarketDataError(f"Candle history unavailable: {payload.get('errmsg', status)}")

        fields = ("t", "o", "h", "l", "c", "v")
        arrays = [payload.get(field) for field in fields]
        if any(not isinstance(values, list) for values in arrays):
            raise MarketDataError("Candle response arrays are missing or invalid")
        lengths = {len(values) for values in arrays}
        if len(lengths) != 1 or not lengths or next(iter(lengths)) == 0:
            raise MarketDataError("Candle response arrays have inconsistent lengths")
        if next(iter(lengths)) > count:
            raise MarketDataError("Candle response exceeds requested count")

        now = int(self._clock())
        interval_seconds = (
            {"D": 86_400, "1D": 86_400, "2D": 172_800, "3D": 259_200}.get(resolution)
            if resolution in {"D", "1D", "2D", "3D"}
            else int(resolution) * 60
        )
        candles: list[Candle] = []
        previous_timestamp = -1
        for index, values in enumerate(zip(*arrays)):
            timestamp_raw, open_raw, high_raw, low_raw, close_raw, volume_raw = values
            if not isinstance(timestamp_raw, int) or isinstance(timestamp_raw, bool) or timestamp_raw <= previous_timestamp:
                raise MarketDataError("Candle timestamps must be strictly increasing integers")
            previous_timestamp = timestamp_raw
            # Nobitex UDF OHLC prices are already in Toman (unlike stats/orderbook Rials).
            opening = _positive(open_raw, "candle.open")
            high = _positive(high_raw, "candle.high")
            low = _positive(low_raw, "candle.low")
            close = _positive(close_raw, "candle.close")
            volume = _decimal(volume_raw, "candle.volume")
            if volume < 0 or low > min(opening, close) or high < max(opening, close) or low > high:
                raise MarketDataError(f"Invalid OHLCV values at candle index {index}")
            closed = timestamp_raw + interval_seconds <= now
            candles.append(Candle(timestamp_raw, opening, high, low, close, volume, closed))
        return tuple(candles)

    def get_order_book(self, symbol: str) -> OrderBook:
        normalized_symbol = self._validate_symbol(symbol)
        payload = self._get(f"/v3/orderbook/{normalized_symbol}", {})
        if payload.get("status") != "ok":
            raise MarketDataError("Invalid order-book response")

        update_raw = payload.get("lastUpdate")
        if not isinstance(update_raw, (int, float)) or isinstance(update_raw, bool):
            raise MarketDataError("Order-book lastUpdate must be a millisecond timestamp")
        update_ms = int(update_raw)
        now_ms = int(self._clock() * 1000)
        age_ms = now_ms - update_ms
        if age_ms < -5_000 or age_ms > self._max_book_age_ms:
            raise MarketDataError(f"Order book is stale or has an invalid timestamp (age_ms={age_ms})")

        bids = self._parse_levels(payload.get("bids"), "bids")
        asks = self._parse_levels(payload.get("asks"), "asks")
        if not bids or not asks:
            raise MarketDataError("Order book must contain both bids and asks")
        if any(bids[i].price_toman < bids[i + 1].price_toman for i in range(len(bids) - 1)):
            raise MarketDataError("Bid levels must be sorted from highest to lowest price")
        if any(asks[i].price_toman > asks[i + 1].price_toman for i in range(len(asks) - 1)):
            raise MarketDataError("Ask levels must be sorted from lowest to highest price")
        best_bid, best_ask = bids[0].price_toman, asks[0].price_toman
        if best_bid >= best_ask:
            raise MarketDataError("Order book is crossed or inconsistent")

        last_trade = _positive(payload.get("lastTradePrice"), "lastTradePrice") / RIALS_PER_TOMAN
        spread = best_ask - best_bid
        midpoint = (best_ask + best_bid) / Decimal("2")
        return OrderBook(
            symbol=normalized_symbol,
            last_update_ms=update_ms,
            last_trade_price_toman=last_trade,
            bids=bids,
            asks=asks,
            spread_toman=spread,
            spread_percent=(spread / midpoint) * Decimal("100"),
        )

    @staticmethod
    def _validate_symbol(symbol: str) -> str:
        if not isinstance(symbol, str):
            raise ValueError("symbol must be a string")
        normalized = symbol.strip().upper()
        if not normalized.endswith("IRT") or not normalized[:-3].isalnum():
            raise ValueError("Only Toman/RLS-quoted Nobitex symbols ending in IRT are allowed")
        return normalized

    @staticmethod
    def _parse_levels(raw: Any, field: str) -> tuple[OrderBookLevel, ...]:
        if not isinstance(raw, list):
            raise MarketDataError(f"Order-book {field} must be a list")
        levels: list[OrderBookLevel] = []
        for index, pair in enumerate(raw):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise MarketDataError(f"Invalid {field} level at index {index}")
            price = _positive(pair[0], f"{field}[{index}].price") / RIALS_PER_TOMAN
            quantity = _positive(pair[1], f"{field}[{index}].quantity")
            levels.append(OrderBookLevel(price, quantity))
        return tuple(levels)
