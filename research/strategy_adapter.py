"""No-lookahead adapter from production multi-timeframe analysis to OHLCV replay.

The adapter intentionally has no historical order-book input. It can replay
candle-driven setup stages, but cannot validate spread/depth-dependent entries,
explosive confirmations, or realistic order-book fills.
"""
from __future__ import annotations

from typing import Iterable, Mapping

from virtual_trader.analysis_service import analyze_market_snapshot

INTERVALS = {"5m": 300, "1h": 3600, "4h": 14400}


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
        if row["time"] <= 0 or any(v != v or abs(v) == float("inf") for v in values):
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
):
    """Build replay callback; higher timeframes are strictly as-of each 5m close.

    Output actions are generic replay intents. A buy is only emitted for the
    production setup stage 'buy_confirmed'. No order-book-dependent explosive
    entry can be emitted by this adapter.
    """
    normalized_symbol = str(symbol).strip().upper()
    if not normalized_symbol.endswith("IRT") or not normalized_symbol[:-3].isalnum():
        raise ValueError("Only Nobitex IRT symbols are supported")
    hourly = _normalize_rows(candles_1h, "1h")
    four_hour = _normalize_rows(candles_4h, "4h")

    def signal_fn(replay_symbol, history_5m, current_5m):
        if str(replay_symbol).upper() != normalized_symbol:
            raise ValueError("Replay symbol does not match adapter symbol")
        five = _normalize_rows(history_5m, "5m")
        if not five:
            return {"action": "hold", "reason": "missing_5m_data"}
        decision_close = int(current_5m["time"]) + INTERVALS["5m"]
        # The callback must never receive a candle that was still open at the
        # five-minute decision boundary.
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
        stage = setup.get("stage", "unknown")
        if stage == "buy_confirmed":
            action = "buy"
        elif stage in {"exit", "sell", "sell_confirmed"}:
            action = "sell"
        else:
            action = "hold"
        return {
            "action": action,
            "reason": "production_setup_" + str(stage),
            "decision_time": decision_close,
            "setup_stage": stage,
            "analysis_status": analysis.get("status"),
            "timeframe_candle_times": {
                "5m": (analysis.get("timeframes", {}).get("5m") or {}).get("candle_time"),
                "15m": (analysis.get("timeframes", {}).get("15m") or {}).get("candle_time"),
                "1h": (analysis.get("timeframes", {}).get("1h") or {}).get("candle_time"),
                "4h": (analysis.get("timeframes", {}).get("4h") or {}).get("candle_time"),
            },
            "order_book_available": False,
            "explosive_entry_evaluated": False,
        }

    return signal_fn
