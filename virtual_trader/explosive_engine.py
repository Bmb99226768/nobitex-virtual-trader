"""Dedicated explosive-momentum setup and exit rules for Nobitex IRT paper trading.

This is deliberately separate from the ordinary trend strategy. It produces
research decisions only; an execution/orchestration layer must still enforce
risk limits, freshness, idempotency and actual order-book fill simulation.
"""
from __future__ import annotations

from dataclasses import dataclass

from .fast_momentum import analyze_fast_momentum


@dataclass(frozen=True)
class ExplosiveConfig:
    min_5m: float = 0.45
    min_10m: float = 0.65
    min_15m: float = 0.90
    min_30m: float = 2.50
    min_60m: float = 4.00
    min_relative_volume: float = 1.40
    min_orderbook_imbalance: float = 1.00
    max_spread_percent: float = 1.00
    # Scalp engine must not chase a move that has already expanded materially.
    max_60m_extension: float = 5.5
    max_2h_extension: float = 10.0
    max_3h_extension: float = 15.0
    breakout_buffer_percent: float = 0.15
    min_confirmations: int = 2
    strong_5m_impulse_percent: float = 2.0
    strong_10m_impulse_percent: float = 3.0


@dataclass(frozen=True)
class ExplosiveExitConfig:
    # Short-wave exits are calibrated for frequent, smaller wins rather than
    # waiting for a 20-30% move. Thresholds are gross price moves; fees and
    # slippage are handled separately by the paper execution/risk layer.
    protect_after_gain_percent: float = 3.2
    max_peak_giveback_percent: float = 0.9
    hard_reversal_5m_percent: float = -0.8
    minimum_peak_gain_for_giveback_exit: float = 3.2
    partial_take_profit_gain_percent: float = 3.8
    minimum_current_gain_for_partial: float = 3.2
    partial_exit_fraction: float = 0.5


def _num(value):
    try:
        result = float(value)
        if result != result or abs(result) == float("inf"):
            return None
        return result
    except (TypeError, ValueError, OverflowError):
        return None


def _book_metrics(book):
    # Accept both the normalized Nobitex OrderBook dataclass and plain dicts
    # used by deterministic unit tests and the paper broker.
    if book is None:
        return None, None
    if isinstance(book, dict):
        bids, asks = book.get("bids"), book.get("asks")
        spread_value = book.get("spread_percent")
    else:
        bids, asks = getattr(book, "bids", None), getattr(book, "asks", None)
        spread_value = getattr(book, "spread_percent", None)
    if not isinstance(bids, (list, tuple)) or not isinstance(asks, (list, tuple)) or not bids or not asks:
        return None, None

    def levels(raw):
        result = []
        for item in raw[:5]:
            if isinstance(item, dict):
                p, q = _num(item.get("price_toman", item.get("price"))), _num(item.get("quantity"))
            elif hasattr(item, "price_toman") and hasattr(item, "quantity"):
                p, q = _num(item.price_toman), _num(item.quantity)
            else:
                try:
                    p, q = _num(item[0]), _num(item[1])
                except (TypeError, IndexError):
                    return None
            if p is None or q is None or p <= 0 or q <= 0:
                return None
            result.append((p, q))
        return result

    bid_levels, ask_levels = levels(bids), levels(asks)
    if not bid_levels or not ask_levels:
        return None, None
    bid_value = sum(p * q for p, q in bid_levels)
    ask_value = sum(p * q for p, q in ask_levels)
    imbalance = bid_value / ask_value if ask_value else None
    spread = _num(spread_value)
    if spread is None:
        mid = (bid_levels[0][0] + ask_levels[0][0]) / 2
        spread = ((ask_levels[0][0] - bid_levels[0][0]) / mid * 100) if mid else None
    return imbalance, spread


def _window_return(rows, bars):
    if len(rows) <= bars:
        return None
    start, end = rows[-bars - 1]["close"], rows[-1]["close"]
    return (end / start - 1) * 100 if start > 0 else None


def assess_explosive_entry(candles_5m, order_book, *, current_price=None,
                           config=ExplosiveConfig()):
    """Identify an early, corroborated impulse; reject already-parabolic chases."""
    rows = []
    for item in candles_5m or []:
        if not isinstance(item, dict):
            continue
        row = {key: _num(item.get(key)) for key in ("time", "open", "high", "low", "close", "volume")}
        if any(value is None for value in row.values()):
            continue
        if row["close"] <= 0 or row["low"] <= 0 or row["volume"] < 0:
            continue
        rows.append(row)
    rows.sort(key=lambda x: x["time"])
    dedup = {int(x["time"]): x for x in rows}
    rows = [dedup[k] for k in sorted(dedup)]
    base = {
        "stage": "watch", "score": 0, "confirmations": [],
        "returns": {}, "orderbook_imbalance": None, "spread_percent": None,
        "entry_authorized": False,
    }
    if len(rows) < 13:
        return {**base, "stage": "insufficient_data",
                "reasons": ["برای ارزیابی شکست یک‌ساعته حداقل ۱۳ کندل پنج‌دقیقه‌ای لازم است"]}

    # The scalp decision needs a continuous 60-minute window, not six hours
    # of history. Longer windows remain optional context and never block entry.
    if any(rows[i]["time"] - rows[i - 1]["time"] != 300 for i in range(len(rows) - 12, len(rows))):
        return {**base, "stage": "insufficient_data",
                "reasons": ["در داده یک‌ساعت اخیر وقفه وجود دارد"]}
    returns = {f"{m}m": _window_return(rows, m // 5) for m in (5, 10, 15, 30, 60, 120, 180, 240, 300, 360)}
    base["returns"] = {k: round(v, 3) if v is not None else None for k, v in returns.items()}
    # A 2%/5m or 3%/10m burst is recorded as strong momentum evidence,
    # not a mandatory entry threshold; volume/order-book confirmation remains required.
    base["strong_short_impulse"] = bool(
        (returns["5m"] is not None and returns["5m"] >= config.strong_5m_impulse_percent)
        or (returns["10m"] is not None and returns["10m"] >= config.strong_10m_impulse_percent)
    )

    last = rows[-1]
    prior = rows[-13:-1]
    prior_high = max(x["high"] for x in prior)
    live = _num(current_price)
    decision_price = live if live is not None and live > 0 else last["close"]
    base["live_price"] = round(decision_price, 8)
    base["live_change_from_last_close_percent"] = round(
        (decision_price / last["close"] - 1) * 100, 3
    ) if last["close"] > 0 else None
    # Use the fresh last-trade price for breakout/extension decisions. Closed
    # candles remain the indicator source; live price must not be ignored.
    live_returns = {
        f"{m}m": ((decision_price / rows[-(m // 5) - 1]["close"] - 1) * 100)
        if len(rows) > (m // 5) and rows[-(m // 5) - 1]["close"] > 0 else None
        for m in (5, 10, 15, 30, 60, 120, 180, 240, 300, 360)
    }
    base["live_returns"] = {
        key: round(value, 3) if value is not None else None
        for key, value in live_returns.items()
    }
    # The explosive engine is a live scalper: closed-candle momentum or a
    # multi-hour rise must never substitute for a fresh short-window impulse.
    live_5m = live_returns.get("5m")
    live_10m = live_returns.get("10m")
    live_15m = live_returns.get("15m")
    live_short_impulse = bool(
        live_5m is not None and live_5m >= config.min_5m
        and live_10m is not None and live_10m > 0
        and live_15m is not None and live_15m > 0
        and (
            live_10m >= config.min_10m
            or live_15m >= config.min_15m
        )
    )
    base["live_short_impulse"] = live_short_impulse
    breakout = decision_price >= prior_high * (1 + config.breakout_buffer_percent / 100)
    baseline_volumes = [x["volume"] for x in rows[-21:-1]]
    baseline_volumes.sort()
    median_volume = baseline_volumes[len(baseline_volumes) // 2]
    rvol = last["volume"] / median_volume if median_volume > 0 else None
    imbalance, spread = _book_metrics(order_book)
    volume_flow = analyze_fast_momentum(rows)
    base["volume_trend_ratio_3v3"] = volume_flow.get("volume_trend_ratio_3v3")
    base["buy_pressure_proxy"] = volume_flow.get("buy_pressure_proxy")
    base["volume_demand_confirmed"] = volume_flow.get("volume_demand_confirmed", False)
    base["orderbook_imbalance"] = round(imbalance, 3) if imbalance is not None else None
    base["spread_percent"] = round(spread, 3) if spread is not None else None
    base["relative_volume"] = round(rvol, 3) if rvol is not None else None
    base["breakout"] = bool(breakout)

    # Only a fresh 5m impulse corroborated by 10m or 15m live momentum can
    # qualify. Four-to-six-hour returns are context, never an entry trigger.
    price_impulse = live_short_impulse
    confirmations = []
    if price_impulse:
        confirmations.append("شتاب قیمت در بازه کوتاه")
    if rvol is not None and rvol >= config.min_relative_volume:
        confirmations.append("افزایش غیرعادی حجم کندل اخیر")
    if base["volume_demand_confirmed"]:
        confirmations.append("افزایش پیوسته حجم همراه با فشار خرید مثبت")
    if breakout:
        confirmations.append("شکست سقف ۶۰ دقیقه اخیر")
    if imbalance is not None and imbalance >= config.min_orderbook_imbalance:
        confirmations.append("برتری تقاضا در دفتر سفارش")
    if returns["5m"] is not None and returns["10m"] is not None:
        if returns["5m"] > 0 and returns["5m"] > returns["10m"] / 2:
            confirmations.append("تداوم شتاب در آخرین کندل")
    base["confirmations"] = confirmations
    base["score"] = len(confirmations)

    two_hour = max(v for v in (returns["120m"], live_returns["120m"]) if v is not None) if any(v is not None for v in (returns["120m"], live_returns["120m"])) else None
    three_hour = max(v for v in (returns["180m"], live_returns["180m"]) if v is not None) if any(v is not None for v in (returns["180m"], live_returns["180m"])) else None
    four_hour = max(v for v in (returns["240m"], live_returns["240m"]) if v is not None) if any(v is not None for v in (returns["240m"], live_returns["240m"])) else None
    five_hour = max(v for v in (returns["300m"], live_returns["300m"]) if v is not None) if any(v is not None for v in (returns["300m"], live_returns["300m"])) else None
    six_hour = max(v for v in (returns["360m"], live_returns["360m"]) if v is not None) if any(v is not None for v in (returns["360m"], live_returns["360m"])) else None
    one_hour = max(v for v in (returns["60m"], live_returns["60m"]) if v is not None) if any(v is not None for v in (returns["60m"], live_returns["60m"])) else None
    overextended = (
        (one_hour is not None and one_hour >= config.max_60m_extension)
        or (two_hour is not None and two_hour >= config.max_2h_extension)
        or (three_hour is not None and three_hour >= config.max_3h_extension)
        or (four_hour is not None and four_hour >= 45.0)
        or (five_hour is not None and five_hour >= 60.0)
        or (six_hour is not None and six_hour >= 80.0)
    )
    spread_ok = spread is not None and 0 <= spread <= config.max_spread_percent
    enough = len(confirmations) >= config.min_confirmations
    if overextended:
        base.update(stage="late_move", reasons=[
            "حرکت در بازه چندساعته بیش از حد گسترش یافته؛ تعقیب قیمت ممنوع"
        ])
    elif enough and breakout and live_short_impulse and spread_ok and base["volume_demand_confirmed"]:
        base.update(stage="explosive_candidate", reasons=[
            "شتاب قیمت، رشد پیوسته حجم، فشار خرید و تقاضای دفتر سفارش هم‌زمان بررسی شده‌اند؛ کنترل ریسک پیش از ورود لازم است"
        ])
    else:
        reasons = []
        if not enough:
            reasons.append("تعداد تأییدهای مستقل برای موج انفجاری کافی نیست")
        if not breakout:
            reasons.append("قیمت هنوز سقف ۶۰ دقیقه اخیر را با قیمت زنده نشکسته؛ ورود تعقیبی ممنوع")
        if not live_short_impulse:
            reasons.append("شتاب زنده ۵ دقیقه‌ای و تأیید ۱۰/۱۵ دقیقه‌ای هم‌زمان برقرار نیست")
        if not base["volume_demand_confirmed"]:
            reasons.append("افزایش پیوسته حجم همراه با فشار خرید هنوز تأیید نشده است")
        if not spread_ok:
            reasons.append("اسپرد دفتر سفارش نامعتبر یا بیش از حد مجاز است")
        base.update(stage="watch", reasons=reasons)
    # This engine never places or authorizes an order by itself.
    return base


def evaluate_explosive_exit(*, entry_price, current_price, peak_price,
                            return_5m_percent, orderbook_imbalance,
                            below_micro_support=False, partial_taken=False,
                            config=ExplosiveExitConfig()):
    """Return hold/protect/partial/exit guidance for an open explosive position."""
    entry, current, peak = map(_num, (entry_price, current_price, peak_price))
    r5, imbalance = _num(return_5m_percent), _num(orderbook_imbalance)
    if any(x is None or x <= 0 for x in (entry, current, peak)):
        return {"action": "invalid_data", "reason": "قیمت ورودی یا جاری معتبر نیست"}
    peak_gain = (peak / entry - 1) * 100
    current_gain = (current / entry - 1) * 100
    giveback = (peak - current) / peak * 100
    if peak_gain >= config.minimum_peak_gain_for_giveback_exit and giveback >= config.max_peak_giveback_percent:
        return {"action": "exit_all", "reason": "بازگشت قیمت از سقف موج از حد حفاظتی عبور کرده",
                "peak_gain_percent": round(peak_gain, 2), "giveback_percent": round(giveback, 2)}
    reversal_signals = sum((
        r5 is not None and r5 <= config.hard_reversal_5m_percent,
        imbalance is not None and imbalance < 0.75,
        bool(below_micro_support),
    ))
    # A confirmed short-term reversal must not wait for the position to first
    # reach the profit-protection threshold. Two independent reversal signals
    # are enough to leave early and prevent a small failed impulse becoming a
    # full stop loss.
    if reversal_signals >= 2:
        return {"action": "exit_all", "reason": "تأیید برگشت کوتاه‌مدت با دو نشانه مستقل؛ خروج فوری برای محدود کردن زیان",
                "peak_gain_percent": round(peak_gain, 2), "current_gain_percent": round(current_gain, 2),
                "reversal_signals": reversal_signals}
    if (
        peak_gain >= config.partial_take_profit_gain_percent
        and current_gain >= config.minimum_current_gain_for_partial
        and not partial_taken
    ):
        return {
            "action": "partial_exit",
            "fraction": config.partial_exit_fraction,
            "reason": "ذخیره نیمی از موقعیت پس از رسیدن موج کوتاه‌مدت به هدف سود؛ باقی موقعیت با حد متحرک مدیریت می‌شود",
            "peak_gain_percent": round(peak_gain, 2),
            "current_gain_percent": round(current_gain, 2),
        }
    if peak_gain >= config.protect_after_gain_percent:
        return {"action": "protect_profit", "reason": "سود به محدوده حفاظتی رسیده؛ حد متحرک باید نزدیک‌تر شود",
                "peak_gain_percent": round(peak_gain, 2), "current_gain_percent": round(current_gain, 2)}
    return {"action": "hold", "reason": "شتاب/سود هنوز شرط خروج انفجاری را فعال نکرده",
            "peak_gain_percent": round(peak_gain, 2), "current_gain_percent": round(current_gain, 2)}
