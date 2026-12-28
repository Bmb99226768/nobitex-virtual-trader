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


def classify_wave_alert(symbol, analysis, previous_state=None, *, now,
                        start_cooldown_seconds=21600,
                        update_cooldown_seconds=10800,
                        max_watch_seconds=21600,
                        rearm_cooldown_seconds=3600):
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
    fast_surge_watch = bool(fast.get("surge_watch"))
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
    momentum = fast_impulse or fast_surge_watch or extended_impulse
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

    # After expiry, require momentum to disappear before a later impulse can
    # start a genuinely new watch. A still-active old wave must not re-arm itself.
    awaiting_fresh_impulse = bool(prior.get("awaiting_fresh_impulse"))
    if not prior_active and awaiting_fresh_impulse:
        if momentum:
            return {"state": prior, "alert": None}
        prior = {**prior, "awaiting_fresh_impulse": False}
    expired_recently = (
        prior.get("last_stage") == "expired_time"
        and now - int(prior.get("expired_at") or 0) < rearm_cooldown_seconds
    )
    if not prior_active and momentum and not expired_recently:
        # A move already extended by a large amount must not be labelled "early".
        late_stage = bool(
            extended_impulse
            or (h2 is not None and h2 >= 12.0)
            or (h1 is not None and h1 >= 10.0)
            or (r4 is not None and r4 >= 12.0)
            or (r5 is not None and r5 >= 18.0)
            or (r6 is not None and r6 >= 25.0)
         ) and not fast_surge_watch
        alert_type = (
            "wave_surge_watch" if fast_surge_watch and not fast_impulse
            else "wave_acceleration_late" if late_stage else "wave_start"
        )
        if alert_type == "wave_surge_watch":
            move_text = "جهش غیرعادی دامنه قیمت و حجم دیده شد؛ هنوز جهت و تداوم حرکت تأیید نشده است."
        elif late_stage:
            move_text = "شتاب جدید پس از رشد قابل‌توجه دیده شده؛ احتمال ورود دیرهنگام وجود دارد."
        else:
            move_text = "نشانه‌های اولیه شتاب صعودی در بازه‌های کوتاه دیده شده است."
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
            "fast_impulse_confirmed": fast_impulse,
        }
        reference_price = _number(fast.get("surge_reference_price")) or price
        header = (
            "هشدار جهش اولیه قیمت/حجم" if alert_type == "wave_surge_watch"
            else "هشدار شتاب صعودی پس از رشد زیاد" if late_stage
            else "هشدار اولیه روند صعودی"
        )
        alert = {
            "type": alert_type,
            "message": (
                f"{header} — ارز: {symbol}\n"
                f"قیمت مرجع تشخیص: {reference_price:,.2f} تومان\n"
                f"{' | '.join(fast_text)}\n"
                f"{move_text} این هشدار تأیید خرید نیست."
            ),
        }
        return {"state": state, "alert": alert}

    if not prior_active:
        return {"state": prior, "alert": None}

    # Expire intraday momentum watches; multi-day trend tracking is separate.
    if start_time and now - int(start_time) >= max_watch_seconds:
        state = {
            **prior, "active": False, "last_stage": "expired_time",
            "expired_at": now, "last_price": price,
            "awaiting_fresh_impulse": True,
        }
        return {"state": state, "alert": {
            "type": "wave_expired",
            "message": (
                f"پایان مهلت پایش کوتاه‌مدت — ارز: {symbol}\\n"
                f"مدت پایش به {max_watch_seconds // 3600} ساعت رسید؛ "
                "این موج از فهرست پایش فعال خارج شد. برای ورود، سیگنال تازه لازم است."
            ),
        }}

    # Promote an earlier anomaly WATCH to a separate confirmation event.
    if fast_impulse and not bool(prior.get("fast_impulse_confirmed")):
        state = {
            **prior, "last_alert_time": now, "last_score": score,
            "peak_score": max(int(prior.get("peak_score") or last_score), score),
            "last_stage": "wave_confirmed", "last_price": price,
            "fast_impulse_confirmed": True,
        }
        return {"state": state, "alert": {
            "type": "wave_confirmed",
            "message": (
                f"تأیید اولیه ادامه موج صعودی — ارز: {symbol}\n"
                "تداوم قیمت و افزایش حجم/تقاضا در کندل‌های کوتاه‌مدت دیده شده است؛ "
                "این پیام به‌تنهایی مجوز خرید نیست."
            ),
        }}

    if start_price and price < start_price * 0.965:
        state = {**prior, "active": False, "last_stage": "invalidated",
                 "invalidated_at": now, "last_price": price}
        # Keep invalidation in internal state/risk analysis, but do not notify:
        # the user requested bullish-only trend notifications.
        return {"state": state, "alert": None}

    peak = max(int(prior.get("peak_score") or last_score), score)
    elapsed = now - last_alert_time
    start_return = ((price / start_price) - 1.0) * 100.0 if start_price else 0.0
    notified = set(int(x) for x in (prior.get("notified_return_milestones") or []))
    # Track progress from the original detection price, not from each scan's
    # moving baseline. Milestones are one-shot per wave.
    reached_levels = [level for level in (3, 6, 10, 15, 25)
                      if start_return + 1e-9 >= level and level not in notified]
    reached = max(reached_levels) if reached_levels else None
    if reached is not None and elapsed >= 60:
        notified.update(level for level in (3, 6, 10, 15, 25) if level <= reached)
        alert = {
            "type": "wave_progress",
            "message": (
                f"ادامه جهش صعودی — ارز: {symbol}\n"
                f"قیمت تشخیص اولیه: {start_price:,.2f} تومان\n"
                f"قیمت فعلی: {price:,.2f} تومان | رشد از زمان تشخیص: {start_return:+.2f}٪\n"
                f"موج از آستانه رشد {reached}٪ عبور کرد. این پیام تأیید خرید نیست."
            ),
        }
        state = {**prior, "last_alert_time": now, "last_score": score,
                 "peak_score": peak, "last_stage": f"progress_{reached}",
                 "last_price": price, "notified_return_milestones": sorted(notified)}
    elif (elapsed >= update_cooldown_seconds
          and start_return >= 2.0 and price >= _number(prior.get("last_price") or start_price)):
        alert = {
            "type": "wave_periodic_update",
            "message": (
                f"گزارش ادامه موج صعودی — ارز: {symbol}\n"
                f"قیمت شروع رصد: {start_price:,.2f} تومان | قیمت فعلی: {price:,.2f} تومان\n"
                f"تغییر از زمان تشخیص: {start_return:+.2f}٪\n"
                "موج همچنان تحت پایش است؛ ورود معاملاتی جداگانه ارزیابی می‌شود."
            ),
        }
        state = {**prior, "last_alert_time": now, "last_score": score,
                 "peak_score": peak, "last_stage": "periodic_update",
                 "last_price": price, "notified_return_milestones": sorted(notified)}
    elif score >= last_score + 2 and elapsed >= update_cooldown_seconds:
        alert = {
            "type": "wave_strengthening",
            "message": f"تقویت روند صعودی — ارز: {symbol}\nقدرت نشانه‌های حرکتی افزایش یافته است؛ بررسی ورود جداگانه انجام می‌شود."
        }
        state = {**prior, "last_alert_time": now, "last_score": score,
                 "peak_score": peak, "last_stage": "strengthening", "last_price": price,
                 "notified_return_milestones": sorted(notified)}
    elif (score <= max(0, peak - 2) and elapsed >= update_cooldown_seconds
          and (h1 is None or h1 < 0)):
        state = {**prior, "last_alert_time": now, "last_score": score,
                 "peak_score": peak, "last_stage": "weakening", "last_price": price,
                 "notified_return_milestones": sorted(notified)}
    else:
        state = {**prior, "last_score": max(last_score, score),
                 "peak_score": peak, "last_price": price,
                 "notified_return_milestones": sorted(notified)}

    if setup == "buy_confirmed" and state.get("last_stage") != "entry_candidate":
        alert = {
            "type": "entry_candidate",
            "message": f"فرصت ورود مجازی تأیید اولیه — ارز: {symbol}\nکنترل ریسک و نقدشوندگی پیش از اجرای مجازی الزامی است."
        }
        state = {**state, "last_stage": "entry_candidate"}
    state["start_time"] = start_time
    state["start_price"] = start_price
    state["fast_impulse_confirmed"] = bool(prior.get("fast_impulse_confirmed")) or fast_impulse
    return {"state": state, "alert": alert}
