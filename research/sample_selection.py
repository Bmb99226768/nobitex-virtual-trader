"""Measured, disjoint behavioral sample selection from Nobitex 5m candles."""
from __future__ import annotations

import math
import statistics
from typing import Mapping, Sequence


def _features(rows: Sequence[Mapping]) -> dict:
    closes = [float(row["close"]) for row in rows if row.get("is_closed", True)]
    if len(closes) < 30 or any(not math.isfinite(x) or x <= 0 for x in closes):
        raise ValueError("At least 30 valid closed positive-price candles are required")
    returns = [(b / a - 1.0) for a, b in zip(closes, closes[1:])]
    volatility = statistics.pstdev(returns) * math.sqrt(288) * 100
    net_return = (closes[-1] / closes[0] - 1.0) * 100
    path_length = sum(abs(value) for value in returns)
    efficiency = abs(net_return) / (path_length * 100) if path_length else 0.0
    return {
        "closed_candles": len(closes),
        "realized_daily_volatility_percent": volatility,
        "net_return_percent": net_return,
        "directional_efficiency": min(1.0, efficiency),
    }


def select_behavioral_sample(
    candles_by_symbol: Mapping[str, Sequence[Mapping]],
    *,
    count_per_group: int = 3,
) -> dict[str, list[dict]]:
    """Select high-volatility, directional-trend and quiet-range groups.

    Groups are disjoint and selected only from measured 5m candle behavior.
    The caller should prefilter the candidate universe by current Nobitex
    liquidity; no symbol-name or single-day-change heuristics are used here.
    """
    if not isinstance(count_per_group, int) or isinstance(count_per_group, bool) or count_per_group < 1:
        raise ValueError("count_per_group must be a positive integer")
    features = {}
    for symbol, rows in candles_by_symbol.items():
        normalized = str(symbol).strip().upper()
        if not normalized.endswith("IRT") or not normalized[:-3].isalnum():
            continue
        try:
            features[normalized] = _features(rows)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    required = count_per_group * 3
    if len(features) < required:
        raise ValueError(f"Need at least {required} valid IRT markets; found {len(features)}")

    remaining = set(features)
    high = sorted(remaining, key=lambda s: (
        features[s]["realized_daily_volatility_percent"], abs(features[s]["net_return_percent"])
    ), reverse=True)[:count_per_group]
    remaining.difference_update(high)

    trend = sorted(remaining, key=lambda s: (
        features[s]["directional_efficiency"], abs(features[s]["net_return_percent"])
    ), reverse=True)[:count_per_group]
    remaining.difference_update(trend)

    quiet = sorted(remaining, key=lambda s: (
        features[s]["realized_daily_volatility_percent"],
        features[s]["directional_efficiency"],
    ))[:count_per_group]

    def rows(symbols, label):
        return [
            {"symbol": symbol, "behavior": label, **features[symbol]}
            for symbol in symbols
        ]

    return {
        "high_volatility": rows(high, "high_volatility"),
        "directional_trend": rows(trend, "directional_trend"),
        "quiet_range": rows(quiet, "quiet_range"),
    }
