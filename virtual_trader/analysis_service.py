"""Pure orchestration for multi-timeframe Nobitex spot-market analysis.

This module consumes already-fetched, normalized, CLOSED candles. It has no
network, account, wallet, order-placement, persistence, or notification access.
"""
from __future__ import annotations

from .fast_momentum import analyze_fast_momentum
from .explosive_engine import assess_explosive_entry
from .strategy import score_explosive_opportunity
from .intraday_engine import (
    aggregate_candles,
    analyze_price_wave,
    calculate_features,
    evaluate_early_setup,
)
from .wave import analyze_long_term_wave
from .swing_engine import analyze_swing_entry


def _closed_candle_rows(items):
    """Adapt Nobitex Candle dataclasses or normalized dicts to analysis rows."""
    rows = []
    for item in items or []:
        if isinstance(item, dict):
            if item.get("is_closed") is False:
                continue
            getter = item.get
            row = {
                "time": getter("time", getter("timestamp")),
                "open": getter("open", getter("open_toman")),
                "high": getter("high", getter("high_toman")),
                "low": getter("low", getter("low_toman")),
                "close": getter("close", getter("close_toman")),
                "volume": getter("volume"),
            }
        else:
            if getattr(item, "is_closed", True) is False:
                continue
            row = {
                "time": getattr(item, "timestamp", None),
                "open": getattr(item, "open_toman", None),
                "high": getattr(item, "high_toman", None),
                "low": getattr(item, "low_toman", None),
                "close": getattr(item, "close_toman", None),
                "volume": getattr(item, "volume", None),
            }
        if all(value is not None for value in row.values()):
            rows.append(row)
    return rows


def _forming_candle_row(items):
    """Return the newest still-forming candle for provisional context only."""
    for item in reversed(items or []):
        if isinstance(item, dict):
            if item.get("is_closed") is not False:
                continue
            getter = item.get
            row = {
                "time": getter("time", getter("timestamp")),
                "open": getter("open", getter("open_toman")),
                "high": getter("high", getter("high_toman")),
                "low": getter("low", getter("low_toman")),
                "close": getter("close", getter("close_toman")),
                "volume": getter("volume"),
            }
        else:
            if getattr(item, "is_closed", True) is not False:
                continue
            row = {
                "time": getattr(item, "timestamp", None),
                "open": getattr(item, "open_toman", None),
                "high": getattr(item, "high_toman", None),
                "low": getattr(item, "low_toman", None),
                "close": getattr(item, "close_toman", None),
                "volume": getattr(item, "volume", None),
            }
        if row.get("time") is not None and row.get("open") is not None:
            return row
    return None


def analyze_market_snapshot(
    *,
    candles_5m,
    candles_1h,
    candles_4h,
    candles_1d=None,
    live_price=None,
    order_book=None,
    day_change_percent=None,
    symbol=None,
):
    """Analyze one RLS market snapshot across 5m/15m/1h/4h and 24-96h.

    15m candles are aggregated only from complete 5m buckets. All indicator
    calculations use closed candles. This returns research stages only; it
    never authorizes or submits an order.
    """
    rows_5m = _closed_candle_rows(candles_5m)
    rows_1h = _closed_candle_rows(candles_1h)
    forming_hourly = _forming_candle_row(candles_1h)
    rows_4h = _closed_candle_rows(candles_4h)
    five = calculate_features(rows_5m, expected_interval_seconds=300)
    fifteen_candles = aggregate_candles(rows_5m, interval_seconds=900)
    fifteen = calculate_features(fifteen_candles, expected_interval_seconds=900)
    hourly = calculate_features(rows_1h, expected_interval_seconds=3600)
    four_hour = calculate_features(rows_4h, expected_interval_seconds=14400)
    short_wave = analyze_price_wave(rows_5m)
    short_wave["fast_momentum"] = analyze_fast_momentum(
        rows_5m, live_price=live_price
    )
    long_wave = analyze_long_term_wave(rows_1h)
    swing_opportunity = analyze_swing_entry(
        rows_4h, _closed_candle_rows(candles_1d), live_price=live_price
    )
    explosive = assess_explosive_entry(rows_5m, order_book, current_price=live_price)
    if symbol is not None and live_price is not None:
        # Missing 24h change must not overwrite the engine's quiet or
        # insufficient-data classification with a generic WATCH state.
        explosive_opportunity = score_explosive_opportunity(
            symbol=symbol, price_toman=live_price,
            day_change_percent=day_change_percent,
            explosive_assessment=explosive, order_book=order_book,
            timeframe_structures={
                key: (frame.get("market_structure") or {}).get("status")
                for key, frame in {
                    "5m": five, "15m": fifteen, "1h": hourly, "4h": four_hour,
                }.items()
            },
        )
    else:
        stage = explosive.get("stage")
        preserved_stage = stage if stage in ("quiet", "insufficient_data", "late_move") else "watch"
        explosive_opportunity = {
            "stage": preserved_stage, "entry_authorized": False,
            "reasons": explosive.get("reasons") or [
                "قیمت زنده و نماد برای ارزیابی فرصت انفجاری لازم است"
            ],
        }

    setup = evaluate_early_setup(
        five,
        fifteen,
        hourly=hourly,
        four_hour=four_hour,
        live_price=live_price,
        price_wave=short_wave,
        live_hourly=forming_hourly,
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
        "swing_opportunity": swing_opportunity,
        "explosive_momentum": explosive,
        "explosive_opportunity": explosive_opportunity,
        "setup": setup,
        "order_authorized": False,
    }
