"""Synchronized multi-timeframe OHLCV collection for several IRT markets."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

from research.nobitex_history import (
    HistoricalDataset, download_history, INTERVAL_SECONDS,
)


@dataclass(frozen=True)
class MarketHistoryBundle:
    symbol: str
    timeframes: Mapping[str, HistoricalDataset]
    common_start: int | None
    common_end: int | None
    complete: bool


def download_market_bundle(
    symbol: str,
    *,
    fetch_page: Callable[[str, str, int, int, int], object],
    end_timestamp: int,
    target_counts: Mapping[str, int],
    page_size: int = 500,
) -> MarketHistoryBundle:
    """Download 5m/1h/4h history for one IRT market using one fixed end time.

    Counts are explicit per timeframe. No missing bar is interpolated. The
    common range is the intersection of available closed-candle ranges.
    """
    required = ("5", "60", "240")
    if set(target_counts) != set(required):
        raise ValueError("target_counts must specify exactly 5, 60 and 240 resolutions")
    datasets = {}
    for resolution in required:
        datasets[resolution] = download_history(
            symbol,
            resolution,
            target_counts[resolution],
            fetch_page=fetch_page,
            page_size=page_size,
            end_timestamp=end_timestamp,
        )
    starts = [data.candles[0]["time"] for data in datasets.values() if data.candles]
    ends = [
        data.candles[-1]["time"] + INTERVAL_SECONDS[resolution]
        for resolution, data in datasets.items() if data.candles
    ]
    common_start = max(starts) if len(starts) == len(required) else None
    common_end = min(ends) if len(ends) == len(required) else None
    overlaps = common_start is not None and common_end is not None and common_start <= common_end
    complete = all(data.complete for data in datasets.values()) and overlaps
    return MarketHistoryBundle(
        symbol=str(symbol).strip().upper(),
        timeframes={"5m": datasets["5"], "1h": datasets["60"], "4h": datasets["240"]},
        common_start=common_start if overlaps else None,
        common_end=common_end if overlaps else None,
        complete=complete,
    )


def download_market_sample(
    symbols,
    *,
    fetch_page: Callable[[str, str, int, int, int], object],
    end_timestamp: int,
    target_counts: Mapping[str, int],
    page_size: int = 500,
) -> dict[str, MarketHistoryBundle]:
    """Collect multiple Nobitex IRT symbols sequentially with isolated failures."""
    results = {}
    errors = {}
    for symbol in symbols:
        normalized = str(symbol).strip().upper()
        try:
            if normalized in results or normalized in errors:
                raise ValueError("Duplicate market symbol")
            results[normalized] = download_market_bundle(
                normalized,
                fetch_page=fetch_page,
                end_timestamp=end_timestamp,
                target_counts=target_counts,
                page_size=page_size,
            )
        except Exception as exc:
            errors[normalized] = f"{type(exc).__name__}: {exc}"
    return {"markets": results, "errors": errors, "real_orders_submitted": 0}
