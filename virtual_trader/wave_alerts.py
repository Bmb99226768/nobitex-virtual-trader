"""Stateful early-wave alert classification; notifications are emitted by caller.

This module deliberately separates informational trend alerts from entry
authorization. State must be persisted by the caller between scheduled runs.
"""
from __future__ import annotations

from copy import deepcopy


def _number(value):
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def classify_wave_alert(symbol, analysis, previous_state=None, *, now,
                        start_cooldown_seconds=21600,
                        update_cooldown_seconds=10800):
    """Return {state, alert}; alert is None or a Persian user-facing event.

    The first alert is intentionally earlier than a buy confirmation. A trend
    start records its timestamp and reference price. Corrections do not erase
    the original start while the close remains above that reference.
    """
    symbol = str(symbol).upper()
    if not symbol.endswith("IRT"):
        raise ValueError("Only Nobitex IRT symbols are supported")
    now = int(now)
    prior = deepcopy(previous_state or {})
    short = analysis.get("short_wave") or {}
    long = analysis.get("long_wave") or {}
    windows = long.get("windows") or {}
    changes = short.get("changes") or {}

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

    # Early impulse: modest acceleration across short windows, optionally
    # supported by a positive 24h background. No single percentage is a buy.
    short_impulse = (
        (h1 is not None and h1 >= 1.0)
        or (h2 is not None and h2 >= 1.8)
        or (h3 is not None and h3 >= 2.5)
    )
    long_support = any(v is not None and v >= 1.5 for v in (d1, d2, d3, d4))
    score = sum(1 for v in (h1, h2, h3, d1, d2, d3, d4) if v is not None and v > 0)
    score += sum(1 for v in (h1, h2, h3) if v is not None and v >= 1.0)
    momentum = short_impulse or (long_support and h1 is not None and h1 > 0)

    setup = (analysis.get("setup") or {}).get("stage")
    prior_active = bool(prior.get("active"))
    start_price = _number(prior.get("start_price"))
    start_time = prior.get("start_time")
    last_alert_time = int(prior.get("last_alert_time") or 0)
    last_score = int(prior.get("last_score") or 0)
    alert = None

    if not prior_active and momentum:
        state = {
            "active": True, "symbol": symbol, "start_time": now,
            "start_price": price, "last_alert_time": now,
            "last_score": score, "last_stage": "wave_start",
            "peak_score": score,
        }
        alert = {
            "type": "wave_start",
            "message": (
                f"هشدار اولیه روند صعودی — ارز: {symbol}\n"
                f"قیمت شروع موج: {price:,.2f} تومان\n"
                "نشانه‌های اولیه شکل‌گیری موج صعودی مشاهده شده است؛ "
                "ارز زیر نظر قرار گیرد. این هشدار تأیید خرید نیست."
            ),
        }
        return {"state": state, "alert": alert}

    if not prior_active:
        return {"state": prior, "alert": None}

    # If the market falls below its original wave reference materially, the
    # wave is considered invalidated; a later impulse may start a fresh wave.
    if start_price and price < start_price * 0.965:
        state = {**prior, "active": False, "last_stage": "invalidated",
                 "invalidated_at": now, "last_price": price}
        return {"state": state, "alert": {
            "type": "wave_invalidated",
            "message": f"هشدار تضعیف موج — ارز: {symbol}\nقیمت به‌طور معنادار زیر مرجع شروع موج قرار گرفته؛ روند قبلی فعلاً معتبر نیست."
        }}

    peak = max(int(prior.get("peak_score") or last_score), score)
    elapsed = now - last_alert_time
    if score >= last_score + 2 and elapsed >= update_cooldown_seconds:
        alert = {
            "type": "wave_strengthening",
            "message": f"تقویت روند صعودی — ارز: {symbol}\nقدرت نشانه‌های حرکتی افزایش یافته است؛ همچنان بررسی ورود جداگانه انجام می‌شود."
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

    # Entry confirmation is a distinct event and cannot be inferred from a
    # wave alert. Caller may route this to the paper-entry decision engine.
    if setup == "buy_confirmed" and state.get("last_stage") != "entry_candidate":
        alert = {
            "type": "entry_candidate",
            "message": f"فرصت ورود مجازی تأیید اولیه — ارز: {symbol}\nشرایط تحلیلی ورود فراهم شده؛ اجرای مجازی باید پس از کنترل ریسک و نقدشوندگی انجام شود."
        }
        state = {**state, "last_stage": "entry_candidate"}
    state["start_time"] = start_time
    state["start_price"] = start_price
    return {"state": state, "alert": alert}
