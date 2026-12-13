"""No-lookahead adapter from production multi-timeframe analysis to OHLCV replay.

Historical order-book data is unavailable. The adapter therefore requires an
explicit assumed spread and applies the production ordinary-entry score/gates.
It cannot validate depth, explosive entries, or historical executable fills.
"""
from __future__ import annotations

import math
from typing import Iterable, Mapping

from virtual_trader.analysis_service import analyze_market_snapshot
from virtual_trader.strategy import score_opportunity

INTERVALS = {"5m": 300, "1h": 3600, "4h": 14400}
MAX_ASSUMED_SPREAD_PERCENT = 2.0


def _normalize_rows(rows: Iterable[Mapping], timeframe: str):
    interval = INTERVALS[timeframe]
    by_time = {}
    for item in rows or ():
        if not isinstance(item, Mapping) or item.get("is_closed") is False:
            continue
        try:
            row = {
                "time": int(item.get("time", item.get("timestamp"))),
                "open": float(item.get("open", item.get("open_toman"))),
                "high": float(item.get("high", item.get("high_toman"))),
                "low": float(item.get("low", item.get("low_toman"))),
                "close": float(item.get("close", item.get("close_toman"))),
                "volume": float(item["volume"]),
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        values = [row[k] for k in ("open", "high", "low", "close", "volume")]
        if row["time"] <= 0 or any(not math.isfinite(v) for v in values):
            continue
        if min(row[k] for k in ("open", "high", "low", "close")) <= 0 or row["volume"] < 0:
            continue
        if row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"]) or row["low"] > row["high"]:
            continue
        by_time[row["time"]] = row
    return [by_time[key] for key in sorted(by_time)]


def _as_of(rows, interval, decision_close_time):
    """Only include bars whose entire interval ended by the decision time."""
    return [row for row in rows if row["time"] + interval <= decision_close_time]


def build_multitimeframe_signal_fn(
    *,
    candles_1h: Iterable[Mapping],
    candles_4h: Iterable[Mapping],
    symbol: str,
    assumed_spread_percent: float,
):
    """Build a replay callback with strict higher-timeframe and entry-gate rules.

    The spread is an explicit scenario assumption, not historical market data.
    A buy intent is emitted only when score_opportunity returns entry_candidate,
    which includes the production volume-demand confirmation gate. The replay
    engine fills at the next 5m open. No order-book-dependent explosive entry
    is evaluated.
    """
    normalized_symbol = str(symbol).strip().upper()
    if not normalized_symbol.endswith("IRT") or not normalized_symbol[:-3].isalnum():
        raise ValueError("Only Nobitex IRT symbols are supported")
    try:
        assumed_spread = float(assumed_spread_percent)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("assumed_spread_percent must be numeric") from None
    if not math.isfinite(assumed_spread) or not 0 <= assumed_spread <= MAX_ASSUMED_SPREAD_PERCENT:
        raise ValueError("assumed_spread_percent must be between 0 and 2")

    hourly = _normalize_rows(candles_1h, "1h")
    four_hour = _normalize_rows(candles_4h, "4h")

    def signal_fn(replay_symbol, history_5m, current_5m):
        if str(replay_symbol).upper() != normalized_symbol:
            raise ValueError("Replay symbol does not match adapter symbol")
        five = _normalize_rows(history_5m, "5m")
        if not five:
            return {"action": "hold", "reason": "missing_5m_data"}
        decision_close = int(current_5m["time"]) + INTERVALS["5m"]
        five = _as_of(five, INTERVALS["5m"], decision_close)
        one_hour = _as_of(hourly, INTERVALS["1h"], decision_close)
        four_hours = _as_of(four_hour, INTERVALS["4h"], decision_close)

        day_change = None
        if len(one_hour) >= 25:
            start, end = one_hour[-25]["close"], one_hour[-1]["close"]
            if start > 0:
                day_change = (end / start - 1) * 100

        price = five[-1]["close"]
        analysis = analyze_market_snapshot(
            candles_5m=five,
            candles_1h=one_hour,
            candles_4h=four_hours,
            live_price=price,
            order_book=None,
            day_change_percent=day_change,
            symbol=normalized_symbol,
        )
        setup = analysis.get("setup") or {}
        setup_stage = setup.get("stage", "unknown")
        opportunity = score_opportunity(
            symbol=normalized_symbol,
            price_toman=price,
            day_change_percent=day_change,
            analysis=analysis,
            order_book={"spread_percent": assumed_spread},
        )
        opportunity_stage = opportunity.get("stage", "watch")

        if opportunity_stage == "entry_candidate":
            action = "buy"
        elif setup_stage in {"exit", "sell", "sell_confirmed"}:
            action = "sell"
        else:
            action = "hold"

        fast_momentum = (analysis.get("short_wave") or {}).get("fast_momentum") or {}
        fast_momentum_stage = (
            "early_impulse" if fast_momentum.get("early_impulse") is True
            else fast_momentum.get("status", "unknown")
        )

        return {
            "action": action,
            "reason": "production_opportunity_" + str(opportunity_stage),
            "decision_time": decision_close,
            "setup_stage": setup_stage,
            "opportunity_stage": opportunity_stage,
            "opportunity_score": opportunity.get("score"),
            "opportunity_reasons": opportunity.get("reasons", []),
            "opportunity_blocks": opportunity.get("blocks", []),
            "analysis_status": analysis.get("status"),
            "timeframe_statuses": {
                name: (analysis.get("timeframes", {}).get(name) or {}).get("status")
                for name in ("5m", "15m", "1h", "4h")
            },
            "setup_reasons": setup.get("reasons", []),
            "explosive_opportunity_stage": (
                analysis.get("explosive_opportunity") or {}
            ).get("stage", "unknown"),
            "fast_momentum_stage": fast_momentum_stage,
            "fast_momentum_diagnostics": {
                "status": fast_momentum.get("status"),
                "early_impulse": fast_momentum.get("early_impulse"),
                "windows": fast_momentum.get("windows", {}),
                "rvol5m": fast_momentum.get("rvol5m"),
                "volume_trend_ratio_3v3": fast_momentum.get("volume_trend_ratio_3v3"),
                "buy_pressure_proxy": fast_momentum.get("buy_pressure_proxy"),
                "volume_demand_confirmed": fast_momentum.get("volume_demand_confirmed"),
                "reasons": fast_momentum.get("reasons", []),
            },
            "timeframe_candle_times": {
                "5m": (analysis.get("timeframes", {}).get("5m") or {}).get("candle_time"),
                "15m": (analysis.get("timeframes", {}).get("15m") or {}).get("candle_time"),
                "1h": (analysis.get("timeframes", {}).get("1h") or {}).get("candle_time"),
                "4h": (analysis.get("timeframes", {}).get("4h") or {}).get("candle_time"),
            },
            "order_book_available": False,
            "assumed_spread_percent": assumed_spread,
            "explosive_entry_evaluated": False,
            "risk_context": {
                "atr_5m": (analysis.get("timeframes", {}).get("5m") or {}).get("atr14"),
                "recent_candles_5m": (analysis.get("timeframes", {}).get("5m") or {}).get("recent_candles", []),
            },
        }

    return signal_fn
