"""Long-horizon closed-candle price-wave measurements for Nobitex RLS markets.

Input candles must already be normalized to {time, open, high, low, close, volume}
and must represent CLOSED 1-hour candles. This module never emits trade orders.
"""
from __future__ import annotations

import math


WINDOWS_HOURS = (24, 48, 72, 96)


def analyze_long_term_wave(hourly_candles):
    """Calculate cumulative 24/48/72/96h returns without crossing data gaps.

    Requires exactly contiguous hourly observations for each requested window.
    The returned start_time/start_price make the beginning of each detected
    move auditable. Missing or malformed windows are reported as unavailable.
    """
    rows = []
    for item in hourly_candles or []:
        if not isinstance(item, dict):
            continue
        try:
            row = {key: float(item[key]) for key in ("time", "open", "high", "low", "close", "volume")}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in row.values()):
            continue
        if row["time"] <= 0 or min(row[k] for k in ("open", "high", "low", "close")) <= 0 or row["volume"] < 0:
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]) or row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        rows.append(row)
    rows.sort(key=lambda x: x["time"])
    unique = {int(row["time"]): row for row in rows}
    rows = [unique[key] for key in sorted(unique)]
    result = {"status": "ok", "windows": {}, "latest_time": int(rows[-1]["time"]) if rows else None}
    for hours in WINDOWS_HOURS:
        window = rows[-(hours + 1):]
        if len(window) != hours + 1 or any(
            int(window[i]["time"] - window[i - 1]["time"]) != 3600
            for i in range(1, len(window))
        ):
            result["windows"][f"{hours}h"] = {"available": False, "reason": "داده پیوسته کافی نیست"}
            continue
        start, end = window[0], window[-1]
        change = (end["close"] / start["close"] - 1.0) * 100.0
        result["windows"][f"{hours}h"] = {
            "available": True,
            "change_percent": round(change, 3),
            "start_time": int(start["time"]),
            "start_price": start["close"],
            "end_time": int(end["time"]),
            "end_price": end["close"],
        }
    return result
