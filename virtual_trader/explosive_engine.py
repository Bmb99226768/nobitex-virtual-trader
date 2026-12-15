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
    min_5m: float = 0.70
    min_10m: float = 1.10
    min_15m: float = 1.50
    min_30m: float = 2.50
    min_60m: float = 4.00
    min_relative_volume: float = 1.80
    min_orderbook_imbalance: float = 1.15
    max_spread_percent: float = 1.20
    max_2h_extension: float = 20.0
    max_3h_extension: float = 30.0
    breakout_buffer_percent: float = 0.15
    min_confirmations: int = 3


@dataclass(frozen=True)
class ExplosiveExitConfig:
    first_take_profit_percent: float = 5.5
    first_take_profit_fraction: float = 0.5
    protect_after_gain_percent: float = 20.0
    max_peak_giveback_percent: float = 9.0
    hard_reversal_5m_percent: float = -2.0
    minimum_peak_gain_for_giveback_exit: float = 15.0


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
    if len(rows) < 73:
        return {**base, "stage": "insufficient_data",
                "reasons": ["برای ارزیابی موج انفجاری تا ۶ ساعت، حداقل ۷۳ کندل پنج‌دقیقه‌ای لازم است"]}

    # Do not bridge gaps: a missing candle invalidates the impulse window.
    if any(rows[i]["time"] - rows[i - 1]["time"] != 300 for i in range(len(rows) - 72, len(rows))):
        return {**base, "stage": "insufficient_data",
                "reasons": ["در داده کندلی ۶ ساعت اخیر وقفه وجود دارد"]}
    returns = {f"{m}m": _window_return(rows, m // 5) for m in (5, 10, 15, 30, 60, 120, 180, 240, 300, 360)}
    base["returns"] = {k: round(v, 3) if v is not None else None for k, v in returns.items()}

    last = rows[-1]
    prior = rows[-13:-1]
    prior_high = max(x["high"] for x in prior)
    breakout = last["close"] >= prior_high * (1 + config.breakout_buffer_percent / 100)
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

    price_impulse = any(
        returns[f"{m}m"] is not None and returns[f"{m}m"] >= threshold
        for m, threshold in ((5, config.min_5m), (10, config.min_10m),
                             (15, config.min_15m), (30, config.min_30m),
                             (60, config.min_60m), (240, 8.0),
                             (300, 12.0), (360, 16.0))
    )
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

    two_hour = returns["120m"]
    three_hour = returns["180m"]
    four_hour = returns["240m"]
    five_hour = returns["300m"]
    six_hour = returns["360m"]
    overextended = (
        (two_hour is not None and two_hour >= config.max_2h_extension)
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
    elif enough and spread_ok and base["volume_demand_confirmed"]:
        base.update(stage="explosive_candidate", reasons=[
            "شتاب قیمت، رشد پیوسته حجم، فشار خرید و تقاضای دفتر سفارش هم‌زمان بررسی شده‌اند؛ کنترل ریسک پیش از ورود لازم است"
        ])
    else:
        # Keep the watchlist selective: a market with no measurable impulse
        # must be quiet, not automatically promoted to WATCH. Require at least
        # two independent clues and at least one price/structure/volume-demand
        # clue; order-book imbalance alone is not enough.
        # Count independent evidence families, not correlated indicators:
        # price/structure, volume/demand, and order-book pressure.
        price_structure_evidence = bool(
            price_impulse or breakout or (
                returns["5m"] is not None and returns["10m"] is not None
                and returns["5m"] > 0
                and returns["5m"] > returns["10m"] / 2
            )
        )
        volume_evidence = bool(
            (rvol is not None and rvol >= config.min_relative_volume)
            or base["volume_demand_confirmed"]
        )
        orderbook_evidence = bool(
            imbalance is not None
            and imbalance >= config.min_orderbook_imbalance
        )
        watch_evidence = sum((
            price_structure_evidence, volume_evidence, orderbook_evidence,
        ))
        reasons = []
        if not enough:
            reasons.append("تعداد تأییدهای مستقل برای موج انفجاری کافی نیست")
        if not base["volume_demand_confirmed"]:
            reasons.append("افزایش پیوسته حجم همراه با فشار خرید هنوز تأیید نشده است")
        if not spread_ok:
            reasons.append("اسپرد دفتر سفارش نامعتبر یا بیش از حد مجاز است")
        if watch_evidence >= 2 and (
            price_structure_evidence or volume_evidence
        ):
            base.update(stage="watch", reasons=reasons)
        else:
            base.update(
                stage="quiet",
                reasons=["شواهد کافی برای شروع یا تقویت موج انفجاری دیده نشد"],
            )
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
    if peak_gain >= config.protect_after_gain_percent and reversal_signals >= 2:
        return {"action": "exit_all", "reason": "چرخش سریع فشار بازار و شکست ساختار کوتاه‌مدت",
                "peak_gain_percent": round(peak_gain, 2), "current_gain_percent": round(current_gain, 2)}
    if current_gain + 1e-9 >= config.first_take_profit_percent and not partial_taken:
        return {
            "action": "partial_exit",
            "fraction": config.first_take_profit_fraction,
            "reason": "هدف اولیه سود محقق شد؛ نیمی از موقعیت ذخیره و باقی با حد متحرک محافظت شود",
            "current_gain_percent": round(current_gain, 2),
        }
    if peak_gain >= config.protect_after_gain_percent:
        return {"action": "protect_profit", "reason": "سود به محدوده حفاظتی رسیده؛ حد متحرک باید نزدیک‌تر شود",
                "peak_gain_percent": round(peak_gain, 2), "current_gain_percent": round(current_gain, 2)}
    return {"action": "hold", "reason": "شتاب/سود هنوز شرط خروج انفجاری را فعال نکرده",
            "peak_gain_percent": round(peak_gain, 2), "current_gain_percent": round(current_gain, 2)}
