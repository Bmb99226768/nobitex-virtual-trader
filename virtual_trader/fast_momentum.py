"""Fast early-impulse metrics from Nobitex closed 5-minute candles.

This layer is informational only. It never authorizes an entry or an order.
"""
from __future__ import annotations

import math
import statistics


def _finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def analyze_fast_momentum(candles, *, live_price=None):
    """Measure 5/10/15/30/60m returns, volume expansion and candle quality."""
    rows = []
    for item in candles or []:
        if not isinstance(item, dict):
            continue
        try:
            row = {key: float(item[key]) for key in
                   ("time", "open", "high", "low", "close", "volume")}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in row.values()):
            continue
        if row["time"] <= 0 or min(row[k] for k in
                ("open", "high", "low", "close")) <= 0 or row["volume"] < 0:
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]):
            continue
        if row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        rows.append(row)
    rows.sort(key=lambda item: item["time"])
    unique = {int(item["time"]): item for item in rows}
    rows = [unique[key] for key in sorted(unique)]
    result = {
        "windows": {}, "rvol5m": None, "acceleration5m": None,
        "close_location": None, "last_candle_change": None,
        "live_change_from_close": None, "early_impulse": False,
        "corroboration": [], "reasons": [],
    }
    if len(rows) < 13:
        result["status"] = "insufficient_data"
        return result

    # Every window must be contiguous; never bridge missing market data.
    last = rows[-1]
    for minutes in (5, 10, 15, 30, 60):
        bars = minutes // 5
        window = rows[-(bars + 1):]
        if len(window) != bars + 1:
            continue
        if any(window[i]["time"] - window[i - 1]["time"] != 300
               for i in range(1, len(window))):
            continue
        base = window[0]["close"]
        result["windows"][f"{minutes}m"] = round(
            (last["close"] / base - 1.0) * 100.0, 3
        ) if base > 0 else None

    previous = rows[-2]
    result["last_candle_change"] = round(
        (last["close"] / previous["close"] - 1.0) * 100.0, 3
    ) if previous["close"] > 0 else None
    result["acceleration5m"] = round(
        result["last_candle_change"] -
        (previous["close"] / rows[-3]["close"] - 1.0) * 100.0, 3
    ) if rows[-3]["close"] > 0 else None

    baseline = [row["volume"] for row in rows[-21:-1]]
    median_volume = statistics.median(baseline) if baseline else 0
    result["rvol5m"] = round(last["volume"] / median_volume, 3) if median_volume > 0 else None

    # Compare consecutive closed-candle volume blocks, not just one noisy bar.
    recent3, prior3 = rows[-3:], rows[-6:-3]
    recent_volume = statistics.fmean(row["volume"] for row in recent3)
    prior_volume = statistics.fmean(row["volume"] for row in prior3)
    result["volume_trend_ratio_3v3"] = (
        round(recent_volume / prior_volume, 3) if prior_volume > 0 else None
    )
    pressure_volume = total_volume = 0.0
    for row in rows[-6:]:
        span = row["high"] - row["low"]
        if span <= 0:
            continue
        # OHLCV cannot reveal actual buyer-initiated volume. This signed
        # candle-pressure proxy weights volume by body direction and close location.
        body_pressure = (row["close"] - row["open"]) / span
        close_pressure = 2 * ((row["close"] - row["low"]) / span) - 1
        pressure_volume += row["volume"] * (0.7 * body_pressure + 0.3 * close_pressure)
        total_volume += row["volume"]
    pressure = pressure_volume / total_volume if total_volume > 0 else None
    result["buy_pressure_proxy"] = round((pressure + 1) / 2, 3) if pressure is not None else None
    result["volume_demand_confirmed"] = bool(
        result["volume_trend_ratio_3v3"] is not None
        and result["volume_trend_ratio_3v3"] >= 1.10
        and result["buy_pressure_proxy"] is not None
        and result["buy_pressure_proxy"] >= 0.55
    )

    candle_range = last["high"] - last["low"]
    if candle_range > 0:
        result["close_location"] = round(
            (last["close"] - last["low"]) / candle_range, 3
        )

    live = _finite(live_price)
    if live is not None and live > 0 and last["close"] > 0:
        result["live_change_from_close"] = round(
            (live / last["close"] - 1.0) * 100.0, 3
        )

    windows = result["windows"]
    impulse = (
        (windows.get("5m") is not None and windows["5m"] >= 0.55)
        or (windows.get("10m") is not None and windows["10m"] >= 0.85)
        or (windows.get("15m") is not None and windows["15m"] >= 1.10)
        or (windows.get("30m") is not None and windows["30m"] >= 1.60)
    )
    corroboration = []
    if result["rvol5m"] is not None and result["rvol5m"] >= 1.35:
        corroboration.append("افزایش حجم کندل اخیر")
    if result["volume_demand_confirmed"]:
        corroboration.append("رشد پیوسته حجم همراه با فشار خرید مثبت")
    elif result["volume_trend_ratio_3v3"] is not None:
        result["reasons"].append("افزایش حجم یا فشار خرید هنوز تأیید نشده")
    if result["acceleration5m"] is not None and result["acceleration5m"] >= 0.25:
        corroboration.append("افزایش شتاب")
    if (result["close_location"] is not None
            and result["close_location"] >= 0.70
            and (result["last_candle_change"] or 0) > 0):
        corroboration.append("بسته‌شدن کندل نزدیک سقف")
    positive_windows = sum(
        1 for key in ("5m", "10m", "15m")
        if windows.get(key) is not None and windows[key] > 0
    )
    if positive_windows >= 2:
        corroboration.append("هم‌جهتی بازه‌های کوتاه")
    result["corroboration"] = corroboration
    result["early_impulse"] = bool(impulse and len(corroboration) >= 1)
    if impulse:
        result["reasons"].append("شتاب مثبت در یکی از بازه‌های ۵ تا ۳۰ دقیقه")
    result["reasons"].extend(corroboration)
    result["status"] = "ok"
    return result
