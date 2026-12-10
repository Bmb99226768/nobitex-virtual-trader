"""Pure orchestration for multi-timeframe Nobitex spot-market analysis.

This module consumes already-fetched, normalized, CLOSED candles. It has no
network, account, wallet, order-placement, persistence, or notification access.
"""
from __future__ import annotations

from .intraday_engine import (
    aggregate_candles,
    analyze_price_wave,
    calculate_features,
    evaluate_early_setup,
)
from .wave import analyze_long_term_wave


def analyze_market_snapshot(
    *,
    candles_5m,
    candles_1h,
    candles_4h,
    live_price=None,
):
    """Analyze one RLS market snapshot across 5m/15m/1h/4h and 24-96h.

    15m candles are aggregated only from complete 5m buckets. All indicator
    calculations use closed candles. This returns research stages only; it
    never authorizes or submits an order.
    """
    five = calculate_features(candles_5m, expected_interval_seconds=300)
    fifteen_candles = aggregate_candles(candles_5m, interval_seconds=900)
    fifteen = calculate_features(fifteen_candles, expected_interval_seconds=900)
    hourly = calculate_features(candles_1h, expected_interval_seconds=3600)
    four_hour = calculate_features(candles_4h, expected_interval_seconds=14400)
    short_wave = analyze_price_wave(candles_5m)
    long_wave = analyze_long_term_wave(candles_1h)

    setup = evaluate_early_setup(
        five,
        fifteen,
        hourly=hourly,
        four_hour=four_hour,
        live_price=live_price,
        price_wave=short_wave,
    )
    return {
        "status": "ok" if all(
            item.get("status") == "ok" for item in (five, fifteen, hourly, four_hour)
        ) else "insufficient_data",
        "timeframes": {
            "5m": five,
            "15m": fifteen,
            "1h": hourly,
            "4h": four_hour,
        },
        "short_wave": short_wave,
        "long_wave": long_wave,
        "setup": setup,
        "order_authorized": False,
    }
