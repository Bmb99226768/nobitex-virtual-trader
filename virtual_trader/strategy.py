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
    if score < float(buy_score):
        return {"stage": "watch", "score": round(score, 1),
                "reasons": reasons + [f"امتیاز {score:.1f} کمتر از حد لازم {buy_score:.1f} است"],
                "entry_authorized": False}
    return {"stage": "entry_candidate", "score": round(score, 1),
            "reasons": reasons + ["شرایط تحلیلی اولیه ورود تأیید شده؛ کنترل ریسک و اجرای دفتر سفارش هنوز الزامی است"],
            "entry_authorized": False}
