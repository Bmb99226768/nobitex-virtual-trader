"""Independent 2-5 day swing-entry research engine.

Uses CLOSED 4h and daily candles only. It never submits orders.
"""
from __future__ import annotations

import math
import statistics


def _rows(items):
    result = []
    for item in items or []:
        if isinstance(item, dict):
            get = item.get
            row = {k: get(k, get({"time": "timestamp", "open": "open_toman", "high": "high_toman",
                                  "low": "low_toman", "close": "close_toman"}.get(k, k)))
                   for k in ("time", "open", "high", "low", "close", "volume")}
            if get("is_closed") is False:
                continue
        else:
            if getattr(item, "is_closed", True) is False:
                continue
            row = {"time": getattr(item, "timestamp", None),
                   "open": getattr(item, "open_toman", None),
                   "high": getattr(item, "high_toman", None),
                   "low": getattr(item, "low_toman", None),
                   "close": getattr(item, "close_toman", None),
                   "volume": getattr(item, "volume", None)}
        try:
            row = {k: float(v) for k, v in row.items()}
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in row.values()):
            continue
        if row["time"] <= 0 or min(row[k] for k in ("open", "high", "low", "close")) <= 0 or row["volume"] < 0:
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]) or row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        result.append(row)
    result.sort(key=lambda x: x["time"])
    unique = {int(x["time"]): x for x in result}
    return [unique[k] for k in sorted(unique)]


def _ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    value = statistics.fmean(values[:period])
    for item in values[period:]:
        value = alpha * item + (1 - alpha) * value
    return value


def analyze_swing_entry(candles_4h, candles_1d, live_price=None):
    """Evaluate an independently actionable 2-5 day trend, rejecting late chases."""
    base = {"stage": "watch", "score": 0, "entry_authorized": False,
            "engine": "swing", "horizon": "2-5 days", "metrics": {}, "reasons": []}
    h4, daily = _rows(candles_4h), _rows(candles_1d)
    if len(h4) < 31 or len(daily) < 4:
        return {**base, "stage": "insufficient_data",
                "reasons": ["برای موتور چندروزه حداقل ۳۱ کندل ۴ساعته و ۴ کندل روزانه بسته لازم است"]}
    h4 = h4[-31:]
    daily = daily[-6:]
    if any(int(h4[i]["time"] - h4[i-1]["time"]) != 14400 for i in range(1, len(h4))):
        return {**base, "stage": "insufficient_data", "reasons": ["در داده ۴ساعته وقفه وجود دارد"]}
    if any(int(daily[i]["time"] - daily[i-1]["time"]) != 86400 for i in range(1, len(daily))):
        return {**base, "stage": "insufficient_data", "reasons": ["در داده روزانه وقفه وجود دارد"]}

    closes = [x["close"] for x in h4]
    highs = [x["high"] for x in h4]
    lows = [x["low"] for x in h4]
    vols = [x["volume"] for x in h4]
    price = float(live_price) if live_price is not None else closes[-1]
    if not math.isfinite(price) or price <= 0:
        return {**base, "stage": "watch", "reasons": ["قیمت زنده معتبر نیست"]}

    ret = {f"{hours}h": (closes[-1] / closes[-(hours // 4 + 1)] - 1) * 100
           for hours in (48, 72, 120)}
    ema20 = _ema(closes, 20)
    low_shift = (statistics.fmean(lows[-8:]) / statistics.fmean(lows[-16:-8]) - 1) * 100
    high_shift = (statistics.fmean(highs[-8:]) / statistics.fmean(highs[-16:-8]) - 1) * 100
    volume_ratio = statistics.fmean(vols[-3:]) / statistics.fmean(vols[-9:-3]) if statistics.fmean(vols[-9:-3]) > 0 else None
    daily_change = (daily[-1]["close"] / daily[0]["close"] - 1) * 100
    daily_higher_lows = daily[-1]["low"] > daily[-2]["low"]
    extension = (price / ema20 - 1) * 100 if ema20 else None
    recent_high = max(highs[-12:])
    below_recent_high = (recent_high / price - 1) * 100
    live_vs_last_close = (price / closes[-1] - 1) * 100
    last_close_change = (closes[-1] / closes[-2] - 1) * 100
    previous_volume_mean = statistics.fmean(vols[-9:-3])
    recent_volumes = vols[-3:]
    volume_confirmations = sum(v > previous_volume_mean for v in recent_volumes)

    metrics = {
        "return_48h_percent": round(ret["48h"], 3),
        "return_72h_percent": round(ret["72h"], 3),
        "return_120h_percent": round(ret["120h"], 3),
        "volume_ratio_3v6": round(volume_ratio, 3) if volume_ratio is not None else None,
        "higher_low_shift_percent": round(low_shift, 3),
        "higher_high_shift_percent": round(high_shift, 3),
        "daily_change_percent": round(daily_change, 3),
        "ema20_extension_percent": round(extension, 3) if extension is not None else None,
        "distance_below_12bar_high_percent": round(below_recent_high, 3),
        "live_vs_last_4h_close_percent": round(live_vs_last_close, 3),
        "last_4h_close_change_percent": round(last_close_change, 3),
        "recent_volume_confirmations": volume_confirmations,
    }
    base["metrics"] = metrics

    late = ret["48h"] > 20 or ret["72h"] > 28 or ret["120h"] > 40 or (extension is not None and extension > 6)
    if late:
        return {**base, "stage": "late_move", "metrics": metrics,
                "reasons": ["رشد چندروزه یا فاصله از میانگین بیش از حد گسترش یافته؛ ورود تعقیبی رد شد"]}

    # Trend direction and entry timing are separate decisions. A positive
    # multi-day trend does not authorize buying into a falling 4h candle.
    trend = (low_shift >= 0.15 and high_shift >= 0.15 and
             closes[-1] > (ema20 or float("inf")) and daily_change > 0)
    progress = ret["48h"] >= 1.5 or ret["72h"] >= 2.5 or ret["120h"] >= 4
    volume_ok = (volume_ratio is not None and volume_ratio >= 1.05
                 and volume_confirmations >= 2)
    not_extended = extension is not None and -2.0 <= extension <= 4.5
    # Require an actual turn back above the latest CLOSED 4h close, and
    # rising closes; a price merely above the penultimate close is insufficient.
    recent_recovery = (closes[-1] > closes[-2] and price >= closes[-1]
                       and live_vs_last_close >= 0)
    daily_context = (daily_higher_lows
                     and daily[-1]["close"] > daily[-2]["close"])
    confirmations = sum((trend, progress, volume_ok, not_extended, recent_recovery, daily_context))
    score = confirmations * 12 + min(max(ret["72h"], 0), 12) * 1.2
    base["score"] = round(score, 2)
    if all((trend, progress, volume_ok, not_extended, recent_recovery, daily_context)):
        return {**base, "stage": "swing_entry_candidate", "entry_authorized": True, "metrics": metrics,
                "reasons": [
                    "سقف‌ها و کف‌های ساختار ۴ساعته هر دو رو به افزایش‌اند",
                    "رشد ۲ تا ۵ روزه هنوز وارد محدوده تعقیب دیرهنگام نشده",
                    "حداقل دو مورد از سه کندل اخیر، افزایش حجم نسبت به دوره قبل دارند",
                    "قیمت زنده بالاتر از آخرین بسته‌شدن ۴ساعته و دو بسته‌شدن اخیر صعودی است",
                    "ساختار روزانه هم‌زمان کف و بسته‌شدن بالاتری ثبت کرده است",
                ]}
    reasons = []
    if not trend: reasons.append("سقف‌ها و کف‌های ۴ساعته و روند میانگین/روزانه هم‌جهت نیستند")
    if not progress: reasons.append("رشد معنادار در بازه ۲ تا ۵ روزه هنوز شکل نگرفته")
    if not volume_ok: reasons.append("افزایش حجم در دست‌کم دو کندل از سه کندل اخیر تأیید نشده")
    if not not_extended: reasons.append("قیمت نسبت به میانگین روند در نقطه ورود مناسبی نیست")
    if not recent_recovery: reasons.append("قیمت زنده بالای آخرین بسته‌شدن ۴ساعته نیست یا دو کندل اخیر صعودی نیستند؛ ورود هنگام ضعف قیمت رد شد")
    if not daily_context: reasons.append("هم‌زمانی کف بالاتر و بسته‌شدن بالاتر در داده روزانه تأیید نشده")
    return {**base, "metrics": metrics, "reasons": reasons}
