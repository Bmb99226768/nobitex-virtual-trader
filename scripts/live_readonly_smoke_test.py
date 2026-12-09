"""One-shot, read-only smoke test against Nobitex public market-data endpoints.

No credentials, account endpoints, wallet access, or order placement are used.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal

# When executed as a file, Python puts scripts/ (not the repository root) on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from market_data.nobitex_public import NobitexPublicMarketData


def plain(value):
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def main() -> None:
    client = NobitexPublicMarketData(timeout_seconds=15, max_orderbook_age_ms=30_000)
    markets = client.get_toman_markets()
    if not markets:
        raise RuntimeError("Nobitex returned no markets inside the configured Toman price filter.")

    # Pick one eligible market only; do not fan out requests across the market list.
    market = markets[0]
    candle_summary = {}
    for resolution in ("5", "15", "60", "240"):
        candles = client.get_candles(market.symbol, resolution, count=3)
        if not candles:
            raise RuntimeError(f"No candle data returned for {market.symbol} at {resolution}m.")
        candle_summary[resolution] = {
            "count": len(candles),
            "latest_close_toman": plain(candles[-1].close_toman),
            "latest_timestamp_utc": datetime.fromtimestamp(
                candles[-1].timestamp, tz=timezone.utc
            ).isoformat(),
            "latest_candle_closed": candles[-1].is_closed,
        }

    book = client.get_order_book(market.symbol)
    # Cross-check UDF candles against the independently sourced stats and order book.
    candle_close = client.get_candles(market.symbol, "5", count=1)[-1].close_toman
    midpoint = (book.bids[0].price_toman + book.asks[0].price_toman) / Decimal("2")
    stats_gap = abs(candle_close - market.price_toman) / market.price_toman * Decimal("100")
    book_gap = abs(candle_close - midpoint) / midpoint * Decimal("100")
    if stats_gap > Decimal("5") or book_gap > Decimal("5"):
        raise RuntimeError(
            f"UDF unit/price cross-check failed: stats_gap={stats_gap}% book_gap={book_gap}%"
        )
    now_ms = int(client._clock() * 1000)
    result = {
        "status": "ok",
        "read_only": True,
        "eligible_toman_markets_count": len(markets),
        "sample_symbol": market.symbol,
        "sample_price_toman": plain(market.price_toman),
        "sample_day_change_percent": plain(market.day_change_percent),
        "candles": candle_summary,
        "price_cross_check": {
            "udf_close_toman": plain(candle_close),
            "market_stats_price_toman": plain(market.price_toman),
            "orderbook_midpoint_toman": plain(midpoint),
            "stats_difference_percent": plain(stats_gap),
            "orderbook_difference_percent": plain(book_gap),
        },
        "order_book": {
            "age_ms": now_ms - book.last_update_ms,
            "best_bid_toman": plain(book.bids[0].price_toman),
            "best_ask_toman": plain(book.asks[0].price_toman),
            "spread_toman": plain(book.spread_toman),
            "spread_percent": plain(book.spread_percent),
            "bid_levels_received": len(book.bids),
            "ask_levels_received": len(book.asks),
        },
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
