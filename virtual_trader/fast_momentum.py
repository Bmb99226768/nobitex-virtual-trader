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
        "surge_watch": False, "surge_reference_price": None,
        "rvol5m_positive": None,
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
    positive_baseline = [volume for volume in baseline if volume > 0]
    median_positive_volume = statistics.median(positive_baseline) if positive_baseline else 0
    result["rvol5m"] = round(last["volume"] / median_volume, 3) if median_volume > 0 else None
    # Zero-volume candles are common in thin IRT books; retain a positive-only
    # baseline so a zero-inclusive median cannot erase relative activity.
    result["rvol5m_positive"] = (
        round(last["volume"] / median_positive_volume, 3)
        if median_positive_volume > 0 else None
    )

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
    # A small positive 5-15m fluctuation is NOT an early uptrend.
    # Require a meaningful cumulative move, continuation in the latest bar,
    # consecutive bullish candle structure, and expanding positive-demand volume.
    w5, w15, w30, w60 = (windows.get(key) for key in ("5m", "15m", "30m", "60m"))
    threshold_met = bool(
        (w15 is not None and w15 >= 2.0 and w5 is not None and w5 >= 0.20)
        or (w30 is not None and w30 >= 3.0 and w15 is not None
            and w15 >= 1.0 and w5 is not None and w5 >= 0.20)
        or (w60 is not None and w60 >= 3.5 and w30 is not None
            and w30 >= 1.5 and w15 is not None and w15 >= 0.5
            and w5 is not None and w5 >= 0.20)
    )
    last_three = rows[-3:]
    bullish_bars = sum(1 for row in last_three if row["close"] > row["open"])
    continuation = (
        bullish_bars >= 2
        and (result["last_candle_change"] or 0) >= 0.20
        and result["close_location"] is not None
        and result["close_location"] >= 0.60
    )
    # A sudden price/volume shock is an early WATCH event, not a buy signal.
    previous_close = previous["close"]
    high_excursion = ((last["high"] / previous_close - 1.0) * 100.0) if previous_close > 0 else 0.0
    close_change = result["last_candle_change"] or 0.0
    positive_rvol = result.get("rvol5m_positive")
    result["surge_watch"] = bool(
        positive_rvol is not None and positive_rvol >= 3.0
        and (close_change >= 2.5 or high_excursion >= 4.0)
    )
    result["surge_reference_price"] = (
        last["close"] if close_change >= 2.5 else last["high"]
    ) if result["surge_watch"] else None

    # Confirm demand with either sustained 3-vs-3 expansion or a strong
    # positive-volume anomaly plus actual candle continuation.
    ratio = result.get("volume_trend_ratio_3v3")
    pressure = result.get("buy_pressure_proxy")
    trend_volume_ok = (
        ratio is not None and ratio >= 1.20
        and pressure is not None and pressure >= 0.55
    )
    positive_baseline_ok = (
        positive_rvol is not None and positive_rvol >= 1.80
        and pressure is not None and pressure >= 0.48
        and continuation
    )
    result["volume_demand_confirmed"] = bool(trend_volume_ok or positive_baseline_ok)
    corroboration = []
    if result["volume_demand_confirmed"]:
        corroboration.append("افزایش پیوسته حجم و فشار تقاضای مثبت")
    else:
        result["reasons"].append("حجم و فشار تقاضا به حد تأیید نرسیده است")
    if continuation:
        corroboration.append("ادامه حرکت در کندل‌های بسته‌شده")
    if result["acceleration5m"] is not None and result["acceleration5m"] >= 0.25:
        corroboration.append("شتاب کندلی مثبت")
    result["corroboration"] = corroboration
    result["early_impulse"] = bool(threshold_met and continuation and result["volume_demand_confirmed"])
    if not threshold_met:
        result["reasons"].append("رشد تجمعی ۱۵/۳۰/۶۰ دقیقه‌ای به آستانه لازم نرسیده است")
    if not continuation:
        result["reasons"].append("تداوم صعود در کندل‌های اخیر تأیید نشده است")
    if result["surge_watch"]:
        result["reasons"].append("جهش غیرعادی دامنه قیمت و حجم شناسایی شد؛ هنوز هشدار خرید نیست")
    if result["early_impulse"]:
        result["reasons"].append("رشد معنادار کوتاه‌مدت با تداوم و افزایش تقاضا تأیید شد")
    result["reasons"].extend(corroboration)
    result["status"] = "ok"
    return result
