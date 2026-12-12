"""Paginated, validated historical OHLCV collection for Nobitex public data.

This module stores no credentials and never fabricates missing candles. It is
intentionally independent of HTTP so the public market-data client can be
injected and pagination behavior can be tested deterministically.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

INTERVAL_SECONDS = {
    "1": 60, "5": 300, "15": 900, "30": 1800, "60": 3600,
    "180": 10800, "240": 14400, "360": 21600, "720": 43200,
    "D": 86400, "1D": 86400, "2D": 172800, "3D": 259200,
}
MAX_PAGE_SIZE = 500


class HistoricalDataError(ValueError):
    """Raised when a historical dataset cannot be trusted for replay."""


@dataclass(frozen=True)
class HistoricalDataset:
    symbol: str
    resolution: str
    candles: tuple[dict, ...]
    requested_count: int
    pages_fetched: int
    missing_intervals: tuple[tuple[int, int], ...]
    complete: bool
    page_diagnostics: tuple[dict, ...] = ()
    termination_reason: str = "unknown"


def _value(candle, name):
    if isinstance(candle, Mapping):
        aliases = {
            "time": ("time", "timestamp"),
            "open": ("open", "open_toman"),
            "high": ("high", "high_toman"),
            "low": ("low", "low_toman"),
            "close": ("close", "close_toman"),
            "volume": ("volume",),
        }
        for key in aliases[name]:
            if candle.get(key) is not None:
                return candle[key]
        return None
    aliases = {
        "time": ("timestamp", "time"),
        "open": ("open_toman", "open"),
        "high": ("high_toman", "high"),
        "low": ("low_toman", "low"),
        "close": ("close_toman", "close"),
        "volume": ("volume",),
    }
    for key in aliases[name]:
        value = getattr(candle, key, None)
        if value is not None:
            return value
    return None


def _normalize_candle(candle):
    if isinstance(candle, Mapping) and candle.get("is_closed") is False:
        return None
    if getattr(candle, "is_closed", True) is False:
        return None
    row = {}
    for field in ("time", "open", "high", "low", "close", "volume"):
        try:
            number = float(_value(candle, field))
        except (TypeError, ValueError, OverflowError):
            raise HistoricalDataError(f"Invalid candle field: {field}") from None
        if not math.isfinite(number):
            raise HistoricalDataError(f"Non-finite candle field: {field}")
        row[field] = int(number) if field == "time" else number
    if row["time"] <= 0 or row["volume"] < 0:
        raise HistoricalDataError("Candle timestamp/volume is invalid")
    if min(row[k] for k in ("open", "high", "low", "close")) <= 0:
        raise HistoricalDataError("Candle prices must be positive")
    if row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"]) or row["low"] > row["high"]:
        raise HistoricalDataError("Candle OHLC relationship is invalid")
    return row


def find_missing_intervals(candles: Iterable[Mapping], resolution: str):
    """Return absent candle-start ranges; never fills or interpolates gaps."""
    if resolution not in INTERVAL_SECONDS:
        raise ValueError("Unsupported Nobitex resolution")
    step = INTERVAL_SECONDS[resolution]
    rows = sorted(candles, key=lambda row: row["time"])
    gaps = []
    for previous, current in zip(rows, rows[1:]):
        delta = current["time"] - previous["time"]
        if delta > step:
            gaps.append((previous["time"] + step, current["time"] - step))
        elif delta < step:
            raise HistoricalDataError("Duplicate or off-grid candle timestamps detected")
    return tuple(gaps)


def download_history(
    symbol: str,
    resolution: str,
    target_count: int,
    *,
    fetch_page: Callable[[str, str, int, int, int], Iterable],
    page_size: int = MAX_PAGE_SIZE,
    end_timestamp: int,
    max_pages: int = 100,
) -> HistoricalDataset:
    """Download newest closed candles using Nobitex UDF's 1-based page parameter.

    The end timestamp remains fixed while page numbers increase. Each response
    contains up to 500 candles; older pages are requested with page=2, 3, ...
    Every request is recorded. Missing candles are never synthesized.
    """
    normalized_symbol = str(symbol).strip().upper()
    if not normalized_symbol.endswith("IRT") or not normalized_symbol[:-3].isalnum():
        raise ValueError("Only Nobitex IRT symbols are supported")
    if resolution not in INTERVAL_SECONDS:
        raise ValueError("Unsupported Nobitex resolution")
    if not isinstance(target_count, int) or isinstance(target_count, bool) or target_count < 2:
        raise ValueError("target_count must be an integer >= 2")
    if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ValueError("page_size must be between 1 and 500")
    if not isinstance(end_timestamp, int) or isinstance(end_timestamp, bool) or end_timestamp <= 0:
        raise ValueError("end_timestamp must be a positive Unix timestamp")
    if not isinstance(max_pages, int) or isinstance(max_pages, bool) or max_pages < 1:
        raise ValueError("max_pages must be positive")

    by_time = {}
    pages = 0
    diagnostics = []
    termination_reason = "target_reached"
    while len(by_time) < target_count and pages < max_pages:
        requested_page = pages + 1
        raw_page = tuple(
            fetch_page(normalized_symbol, resolution, page_size, end_timestamp, requested_page) or ()
        )
        pages += 1
        if not raw_page:
            termination_reason = "api_returned_empty_page"
            diagnostics.append({
                "page": requested_page, "requested_to": end_timestamp,
                "raw_count": 0, "closed_eligible_count": 0,
                "new_unique_count": 0, "oldest_timestamp": None,
                "newest_timestamp": None, "next_page": None,
                "result": "empty_page",
            })
            break

        page_rows = []
        for raw in raw_page:
            row = _normalize_candle(raw)
            if row is not None and row["time"] <= end_timestamp:
                page_rows.append(row)
        if not page_rows:
            termination_reason = "page_had_no_closed_eligible_candles"
            diagnostics.append({
                "page": requested_page, "requested_to": end_timestamp,
                "raw_count": len(raw_page), "closed_eligible_count": 0,
                "new_unique_count": 0, "oldest_timestamp": None,
                "newest_timestamp": None, "next_page": requested_page + 1,
                "result": "no_closed_eligible_candles",
            })
            break

        new_unique = 0
        for row in page_rows:
            timestamp = row["time"]
            existing = by_time.get(timestamp)
            if existing is not None and existing != row:
                raise HistoricalDataError(f"Conflicting duplicate candle at {timestamp}")
            if existing is None:
                new_unique += 1
            by_time[timestamp] = row

        oldest = min(row["time"] for row in page_rows)
        newest = max(row["time"] for row in page_rows)
        diagnostics.append({
            "page": requested_page, "requested_to": end_timestamp,
            "raw_count": len(raw_page), "closed_eligible_count": len(page_rows),
            "new_unique_count": new_unique, "oldest_timestamp": oldest,
            "newest_timestamp": newest, "next_page": requested_page + 1,
            "result": "data",
        })
        if new_unique == 0:
            termination_reason = "page_made_no_unique_progress"
            break

    if len(by_time) >= target_count:
        termination_reason = "target_reached"
    elif pages >= max_pages:
        termination_reason = "maximum_page_limit_reached"

    ordered = tuple(by_time[key] for key in sorted(by_time)[-target_count:])
    gaps = find_missing_intervals(ordered, resolution)
    return HistoricalDataset(
        symbol=normalized_symbol,
        resolution=resolution,
        candles=ordered,
        requested_count=target_count,
        pages_fetched=pages,
        missing_intervals=gaps,
        complete=len(ordered) >= target_count and not gaps,
        page_diagnostics=tuple(diagnostics),
        termination_reason=termination_reason,
    )
