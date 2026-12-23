"""Conservative ranking of Nobitex spot candidates; never submits orders."""
from __future__ import annotations

MIN_PRICE_TOMAN = 1000.0
MAX_PRICE_TOMAN = 500000.0
BUY_SCORE = 75.0


def _float(value):
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def score_opportunity(*, symbol, price_toman, day_change_percent,
                      analysis, order_book, buy_score=BUY_SCORE):
    """Score one market snapshot and explain every gate.

    A high score is necessary but not sufficient: analysis must independently
    return buy_confirmed, and spread/price/overextension hard gates must pass.
    """
    symbol = str(symbol).upper()
    price, day_change = _float(price_toman), _float(day_change_percent)
    if not symbol.endswith("IRT"):
        return {"stage": "rejected", "score": 0, "reasons": ["فقط بازارهای تومانی مجازند"]}
    if price is None or not MIN_PRICE_TOMAN < price < MAX_PRICE_TOMAN:
        return {"stage": "rejected", "score": 0, "reasons": ["قیمت خارج از محدوده مجاز است"]}
    if day_change is None:
        return {"stage": "watch", "score": 0, "reasons": ["درصد تغییر روزانه معتبر نیست"]}

    reasons, score, hard_blocks = [], 0.0, []
    if day_change > 10:
        hard_blocks.append("رشد روزانه بیش از ۱۰٪؛ ورود تعقیبی ممنوع")
    if day_change < -10:
        hard_blocks.append("افت روزانه شدید؛ نیازمند بررسی مجدد ساختار")
    spread = _float((order_book or {}).get("spread_percent"))
    if spread is None or spread < 0:
        hard_blocks.append("اسپرد دفتر سفارش معتبر نیست")
    elif spread > 2.0:
        hard_blocks.append(f"اسپرد {spread:.2f}٪ از سقف ۲٪ بیشتر است")
    if not isinstance(analysis, dict) or analysis.get("status") != "ok":
        return {"stage": "watch", "score": 0, "reasons": ["تحلیل چندتایم‌فریمی کامل نیست"]}

    frames = analysis.get("timeframes") or {}
    five, fifteen, hourly, four_hour = (
        frames.get("5m") or {}, frames.get("15m") or {},
        frames.get("1h") or {}, frames.get("4h") or {},
    )
    for name, frame in (("۵دقیقه", five), ("۱۵دقیقه", fifteen),
                        ("۱ساعت", hourly), ("۴ساعت", four_hour)):
        if frame.get("status") != "ok":
            hard_blocks.append(f"داده تایم‌فریم {name} کافی نیست")

    for name, frame, points in (
        ("۵دقیقه", five, 20), ("۱۵دقیقه", fifteen, 20),
        ("۱ساعت", hourly, 15), ("۴ساعت", four_hour, 10),
    ):
        structure = (frame.get("market_structure") or {}).get("status")
        if structure == "uptrend":
            score += points
            reasons.append(f"ساختار {name} صعودی")
        elif structure == "downtrend":
            hard_blocks.append(f"ساختار {name} نزولی است")

    rsi = _float(five.get("rsi14"))
    if rsi is not None and 50 <= rsi <= 68:
        score += 10
        reasons.append(f"RSI مناسب: {rsi:.1f}")
    elif rsi is None or rsi > 75:
        hard_blocks.append("RSI نامعتبر یا بیش‌ازحد بالا است")

    if _float(five.get("macd_hist")) is not None and five["macd_hist"] > 0:
        score += 8
        reasons.append("شتاب MACD مثبت است")
    if _float(five.get("rvol20")) is not None and five["rvol20"] >= 1.2:
        score += 7
        reasons.append("حجم نسبی بالاتر از میانگین است")

    fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
    volume_demand_confirmed = fast.get("volume_demand_confirmed") is True
    if volume_demand_confirmed:
        score += 10
        reasons.append("حجم در چند کندل متوالی افزایشی و فشار خرید مثبت است")

    if _float(five.get("ema20")) and _float(five.get("ema50")) and five["ema20"] > five["ema50"]:
        score += 10
        reasons.append("EMA۲۰ بالاتر از EMA۵۰ است")

    if hard_blocks:
        return {"stage": "rejected", "score": round(score, 1),
                "reasons": reasons, "blocks": hard_blocks,
                "entry_authorized": False}
    setup_stage = (analysis.get("setup") or {}).get("stage")
    if setup_stage != "buy_confirmed":
        return {"stage": "watch", "score": round(score, 1),
                "reasons": reasons + ["تأیید نهایی ورود هنوز صادر نشده"],
                "entry_authorized": False}
    if not volume_demand_confirmed:
        return {"stage": "watch", "score": round(score, 1),
                "reasons": reasons + ["حجم چند کندل اخیر و فشار خرید هنوز تأیید نشده؛ ورود به تعویق افتاد"],
                "entry_authorized": False}
    if score < float(buy_score):
        return {"stage": "watch", "score": round(score, 1),
                "reasons": reasons + [f"امتیاز {score:.1f} کمتر از حد لازم {buy_score:.1f} است"],
                "entry_authorized": False}
    return {"stage": "entry_candidate", "score": round(score, 1),
            "reasons": reasons + ["شرایط تحلیلی اولیه ورود تأیید شده؛ کنترل ریسک و اجرای دفتر سفارش هنوز الزامی است"],
            "entry_authorized": False}



def score_explosive_opportunity(
    *, symbol, price_toman, day_change_percent, explosive_assessment,
    order_book, timeframe_structures=None, max_spread_percent=1.2,
):
    """Rank a fresh explosive setup without applying the ordinary daily-chase gate.

    The dedicated engine must already have classified the move as an early
    explosive candidate. This remains a paper-entry candidate only; risk sizing,
    order-book execution and orchestration must still approve it.
    """
    symbol = str(symbol).upper()
    price = _float(price_toman)
    day_change = _float(day_change_percent)
    if not symbol.endswith("IRT"):
        return {"stage": "rejected", "reasons": ["فقط بازارهای تومانی مجازند"],
                "entry_authorized": False}
    if price is None or not MIN_PRICE_TOMAN < price < MAX_PRICE_TOMAN:
        return {"stage": "rejected", "reasons": ["قیمت خارج از محدوده مجاز است"],
                "entry_authorized": False}
    stage = (explosive_assessment or {}).get("stage")
    if stage in ("insufficient_data", "quiet"):
        return {
            "stage": stage,
            "score": (explosive_assessment or {}).get("score", 0),
            "reasons": (explosive_assessment or {}).get("reasons") or [
                "داده کافی نیست" if stage == "insufficient_data"
                else "شواهد موج انفجاری کافی نیست"
            ],
            "entry_authorized": False,
        }
    if stage == "late_move":
        return {"stage": "rejected", "reasons": ["موج در بازه کوتاه بیش از حد گسترش یافته؛ تعقیب قیمت ممنوع"],
                "entry_authorized": False}
    if stage != "explosive_candidate":
        return {"stage": "watch", "reasons": ["تأییدهای موج انفجاری هنوز کامل نیست"],
                "entry_authorized": False}

    # Defense in depth: never trust a candidate that lacks a live impulse
    # and a fresh breakout, even if an upstream scorer labels it eligible.
    if (explosive_assessment or {}).get("breakout") is not True:
        return {"stage": "watch", "entry_authorized": False,
                "reasons": ["شکست زنده سقف ۶۰ دقیقه اخیر تأیید نشده؛ ورود انفجاری مسدود شد"]}
    if (explosive_assessment or {}).get("live_short_impulse") is not True:
        return {"stage": "watch", "entry_authorized": False,
                "reasons": ["شتاب زنده کوتاه‌مدت تأیید نشده؛ داده کندلی قدیمی مجوز خرید نیست"]}

    # A short burst is not enough when the 5m market structure itself has not
    # turned bullish. This blocks counter-trend bounces from becoming buys.
    if timeframe_structures is not None:
        structures = {
            key: str((timeframe_structures or {}).get(key) or "unknown").lower()
            for key in ("5m", "15m", "1h", "4h")
        }
        # Do not wait for a lagging 5m structure classifier to declare a
        # complete uptrend: that can make a scalper enter after the impulse.
        # A range/unknown 5m state is acceptable only because fresh live
        # momentum + a 60m breakout + demand are mandatory upstream.
        if structures["5m"] == "downtrend":
            return {
                "stage": "watch", "entry_authorized": False,
                "timeframe_structures": structures,
                "reasons": ["ساختار ۵دقیقه هنوز نزولی است؛ ابتدا باید شکست زنده و تغییر فشار بازار تثبیت شود"],
            }
        opposing = [tf for tf in ("15m", "1h", "4h") if structures[tf] == "downtrend"]
        if opposing:
            return {
                "stage": "watch", "entry_authorized": False,
                "timeframe_structures": structures,
                "reasons": ["ساختار نزولی در تایم‌فریم " + "، ".join(opposing) + "؛ ورود انفجاری خلاف روند بالادست مسدود شد"],
            }

    if isinstance(order_book, dict):
        spread = _float(order_book.get("spread_percent"))
    else:
        spread = _float(getattr(order_book, "spread_percent", None))
    if spread is None or spread < 0 or spread > float(max_spread_percent):
        return {"stage": "rejected", "reasons": ["اسپرد برای ورود موج انفجاری مناسب نیست"],
                "entry_authorized": False}
    # An explosive signal may bypass the ordinary daily-change ceiling, but it
    # must never buy while the latest 10m/15m price structure is already falling.
    # This prevents a brief 5m spike plus volume from authorizing an entry
    # during a broader short-term reversal.
    # Prefer returns recalculated from the fresh last-trade price. Closed-candle
    # returns alone can remain positive after the live impulse has already rolled over.
    assessment = explosive_assessment or {}
    closed_returns = assessment.get("returns") or {}
    live_returns = assessment.get("live_returns") or {}
    # Live returns are mandatory. Closed candles can remain positive after a
    # reversal has already started and must not authorize a new scalp entry.
    return_5m = _float(live_returns.get("5m"))
    return_10m = _float(live_returns.get("10m"))
    return_15m = _float(live_returns.get("15m"))
    if return_5m is None or return_10m is None or return_15m is None:
        return {"stage": "watch",
                "reasons": ["بازده زنده ۵، ۱۰ و ۱۵ دقیقه‌ای برای تأیید ورود کامل نیست"],
                "entry_authorized": False}
    if (return_5m < 0.70 or return_10m <= 0 or return_15m <= 0
            or (return_10m < 1.10 and return_15m < 1.50)):
        return {"stage": "watch",
                "short_window_returns": {"5m": return_5m, "10m": return_10m, "15m": return_15m},
                "reasons": ["شتاب زنده ۵ دقیقه‌ای مثبت نیست یا مومنتوم ۱۰/۱۵ دقیقه‌ای منفی است؛ احتمال توقف موج یا شروع برگشت وجود دارد"],
                "entry_authorized": False}
    return {
        "stage": "explosive_entry_candidate",
        "score": (explosive_assessment or {}).get("score", 0),
        "day_change_percent": day_change,
        "spread_percent": spread,
        "short_window_returns": {"5m": return_5m, "10m": return_10m, "15m": return_15m},
        "reasons": [
            "موتور اختصاصی، شروع حرکت انفجاری را تأیید کرده است",
            "بازده زنده ۵، ۱۰ و ۱۵ دقیقه‌ای مثبت/غیرمنفی است؛ افت شتاب کوتاه‌مدت مانع ورود شد",
            "محدودیت رشد روزانه استراتژی عادی اعمال نشد؛ تازگی موج با بازه‌های ۲ و ۳ ساعته سنجیده شده است",
            "مجوز تحلیلی ورود موتور انفجاری صادر شد؛ اجرای سفارش فقط پس از کنترل ریسک، ظرفیت پوزیشن و عمق دفتر سفارش انجام می‌شود",
        ],
        # This authorizes the candidate to enter the paper-execution risk gates;
        # it is not an exchange order and does not bypass sizing/book validation.
        "entry_authorized": True,
    }
