"""Stateful early-wave alert classification; notifications are emitted by caller.

Fast 5-30 minute impulse alerts are separated from late-stage acceleration and
from entry confirmation. State must be persisted between scheduled runs.
"""
from __future__ import annotations

from copy import deepcopy


def _number(value):
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def _passes_quality_gate(analysis, *, r4, r6, fast):
    """Fail closed unless a meaningful multi-hour uptrend is confirmed.

    Short-lived green candles cannot create a trend alert on their own.
    Thresholds are deliberately conservative and are research parameters,
    not a promise that a 4-5% trade profit will occur.
    """
    frames = analysis.get("timeframes") or {}
    hourly = frames.get("1h") or {}
    four_hour = frames.get("4h") or {}
    hourly_structure = (hourly.get("market_structure") or {}).get("status")
    four_hour_structure = (four_hour.get("market_structure") or {}).get("status")

    # Missing higher-timeframe evidence is not interpreted as bullish.
    if hourly.get("status") != "ok" or four_hour.get("status") != "ok":
        return False, ["داده کافی تایم‌فریم ۱ و ۴ ساعت موجود نیست"]
    if hourly_structure != "uptrend" or four_hour_structure != "uptrend":
        return False, ["ساختار ۱ و ۴ ساعت هم‌زمان صعودی نیست"]
    if r4 is None or r6 is None:
        return False, ["بازده پیوسته ۴ و ۶ ساعت برای ارزیابی موجود نیست"]
    if r6 <= -1.5:
        return False, ["افت خالص ۶ ساعت اخیر نشان‌دهنده ریسک بالای برگشت است"]
    if r4 <= 0 or not (r4 >= 3.5 or r6 >= 5.0):
        return False, ["قدرت حرکت چندساعته به حداقل لازم نرسیده است"]
    if fast.get("volume_demand_confirmed") is not True:
        return False, ["افزایش حجم همراه با فشار خرید تأیید نشده است"]
    return True, []


def classify_wave_alert(symbol, analysis, previous_state=None, *, now,
                        start_cooldown_seconds=21600,
                        update_cooldown_seconds=10800):
    """Return {state, alert}; an alert is informational, never order approval."""
    symbol = str(symbol).upper()
    if not symbol.endswith("IRT"):
        raise ValueError("Only Nobitex IRT symbols are supported")
    now = int(now)
    prior = deepcopy(previous_state or {})
    short = analysis.get("short_wave") or {}
    long = analysis.get("long_wave") or {}
    windows = long.get("windows") or {}
    changes = short.get("changes") or {}
    fast = short.get("fast_momentum") or {}
    fast_windows = fast.get("windows") or {}

    h1 = _number(changes.get("1h"))
    h2 = _number(changes.get("2h"))
    h3 = _number(changes.get("3h"))
    d1 = _number((windows.get("24h") or {}).get("change_percent"))
    d2 = _number((windows.get("48h") or {}).get("change_percent"))
    d3 = _number((windows.get("72h") or {}).get("change_percent"))
    d4 = _number((windows.get("96h") or {}).get("change_percent"))
    price = _number((analysis.get("timeframes") or {}).get("5m", {}).get("close"))
    if price is None or price <= 0:
        return {"state": prior, "alert": None}

    fast_impulse = bool(fast.get("early_impulse"))
    # Hourly percentage alone is not sufficient for an early-wave alert.
    # The fast engine must confirm cumulative price movement, continuation,
    # and expanding positive-demand volume from closed candles.
    explosive = analysis.get("explosive_momentum") or {}
    explosive_returns = explosive.get("returns") or {}
    r4 = _number(explosive_returns.get("240m"))
    r5 = _number(explosive_returns.get("300m"))
    r6 = _number(explosive_returns.get("360m"))
    extended_impulse = (
        (r4 is not None and r4 >= 8.0)
        or (r5 is not None and r5 >= 12.0)
        or (r6 is not None and r6 >= 16.0)
    )
    momentum = fast_impulse or extended_impulse
    quality_ok, quality_rejections = _passes_quality_gate(
        analysis, r4=r4, r6=r6, fast=fast
    )
    score = sum(1 for v in (h1, h2, h3, d1, d2, d3, d4) if v is not None and v > 0)
    score += sum(1 for v in fast_windows.values() if _number(v) is not None and v > 0)
    score += len(fast.get("corroboration") or [])

    setup = (analysis.get("setup") or {}).get("stage")
    prior_active = bool(prior.get("active"))
    start_price = _number(prior.get("start_price"))
    start_time = prior.get("start_time")
    last_alert_time = int(prior.get("last_alert_time") or 0)
    last_score = int(prior.get("last_score") or 0)
    alert = None

    if not prior_active and momentum and not quality_ok:
        # Keep collecting observations, but do not notify on short-term noise.
        # The rejection details are persisted for later diagnostics.
        state = {**prior, "active": False,
                 "last_quality_rejections": quality_rejections,
                 "last_evaluated_at": now}
        return {"state": state, "alert": None}

    if not prior_active and momentum and quality_ok:
        # A move already extended by a large amount must not be labelled "early".
        late_stage = bool(
            extended_impulse
            or (h2 is not None and h2 >= 12.0)
            or (h1 is not None and h1 >= 10.0)
            or (r4 is not None and r4 >= 12.0)
            or (r5 is not None and r5 >= 18.0)
            or (r6 is not None and r6 >= 25.0)
        )
        alert_type = "wave_acceleration_late" if late_stage else "wave_start"
        move_text = (
            "شتاب جدید پس از رشد قابل‌توجه دیده شده؛ احتمال ورود دیرهنگام وجود دارد."
            if late_stage else
            "نشانه‌های اولیه شتاب صعودی در بازه‌های کوتاه دیده شده است."
        )
        fast_text = []
        for key in ("5m", "10m", "15m", "30m"):
            value = _number(fast_windows.get(key))
            if value is not None:
                fast_text.append(f"{key} {value:+.2f}٪")
        for key, value in (("4h", r4), ("5h", r5), ("6h", r6)):
            if value is not None:
                fast_text.append(f"{key} {value:+.2f}٪")
        volume = _number(fast.get("rvol5m"))
        if volume is not None:
            fast_text.append(f"حجم نسبی ۵دقیقه {volume:.2f} برابر")
        state = {
            "active": True, "symbol": symbol, "start_time": now,
            "start_price": price, "last_alert_time": now,
            "last_score": score, "last_stage": alert_type,
            "peak_score": score, "late_stage": late_stage,
        }
        alert = {
            "type": alert_type,
            "message": (
                f"{'هشدار شتاب صعودی پس از رشد زیاد' if late_stage else 'هشدار اولیه روند صعودی'} — ارز: {symbol}\n"
                f"قیمت مرجع تشخیص: {price:,.2f} تومان\n"
                f"{' | '.join(fast_text)}\n"
                f"{move_text} این هشدار تأیید خرید نیست."
            ),
        }
        return {"state": state, "alert": alert}

    if not prior_active:
        return {"state": prior, "alert": None}

    if start_price and price < start_price * 0.965:
        state = {**prior, "active": False, "last_stage": "invalidated",
                 "invalidated_at": now, "last_price": price}
        return {"state": state, "alert": {
            "type": "wave_invalidated",
            "message": f"هشدار تضعیف موج — ارز: {symbol}\nقیمت به‌طور معنادار زیر مرجع شروع موج قرار گرفته؛ روند قبلی فعلاً معتبر نیست."
        }}

    if prior_active and not quality_ok:
        # Do not emit strengthening/entry messages while the higher-timeframe
        # trend or buying-pressure gate is no longer satisfied.
        state = {**prior, "last_quality_rejections": quality_rejections,
                 "last_evaluated_at": now, "last_price": price}
        return {"state": state, "alert": None}

    peak = max(int(prior.get("peak_score") or last_score), score)
    elapsed = now - last_alert_time
    if score >= last_score + 2 and elapsed >= update_cooldown_seconds:
        alert = {
            "type": "wave_strengthening",
            "message": f"تقویت روند صعودی — ارز: {symbol}\nقدرت نشانه‌های حرکتی افزایش یافته است؛ بررسی ورود جداگانه انجام می‌شود."
        }
        state = {**prior, "last_alert_time": now, "last_score": score,
                 "peak_score": peak, "last_stage": "strengthening", "last_price": price}
    elif (score <= max(0, peak - 2) and elapsed >= update_cooldown_seconds
          and (h1 is None or h1 < 0)):
        alert = {
            "type": "wave_weakening",
            "message": f"هشدار تضعیف روند — ارز: {symbol}\nشتاب کوتاه‌مدت کاهش یافته است؛ اصلاح را از شکست روند اصلی تفکیک کنید."
        }
        state = {**prior, "last_alert_time": now, "last_score": score,
                 "peak_score": peak, "last_stage": "weakening", "last_price": price}
    else:
        state = {**prior, "last_score": max(last_score, score),
                 "peak_score": peak, "last_price": price}

    if setup == "buy_confirmed" and state.get("last_stage") != "entry_candidate":
        alert = {
            "type": "entry_candidate",
            "message": f"فرصت ورود مجازی تأیید اولیه — ارز: {symbol}\nکنترل ریسک و نقدشوندگی پیش از اجرای مجازی الزامی است."
        }
        state = {**state, "last_stage": "entry_candidate"}
    state["start_time"] = start_time
    state["start_price"] = start_price
    return {"state": state, "alert": alert}
