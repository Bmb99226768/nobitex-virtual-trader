"""Five-minute feature extraction. Candidate labels are research-only, never orders."""
import math
import statistics
from .trend_engine import classify_market_structure


def _num(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def normalize_ohlcv(candles):
    rows = []
    for item in candles or []:
        if not isinstance(item, dict):
            continue
        row = {k: _num(item.get(k)) for k in ("time", "open", "high", "low", "close", "volume")}
        if any(v is None for v in row.values()):
            continue
        if row["time"] <= 0 or min(row["open"], row["high"], row["low"], row["close"]) <= 0 or row["volume"] < 0:
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]) or row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        rows.append(row)
    rows.sort(key=lambda x: x["time"])
    unique = {int(row["time"]): row for row in rows}
    return [unique[key] for key in sorted(unique)]


def candles_from_udf(payload, now_ts, interval_seconds=300):
    if not isinstance(payload, dict):
        return []
    # data.market_data.get_market_candles already normalizes UDF keys
    # (t/o/h/l/c/v) into descriptive names (time/open/high/low/close/volume).
    # Accept both forms so the live monitor and direct UDF callers share one parser.
    aliases = (
        ("t", "time"), ("o", "open"), ("h", "high"),
        ("l", "low"), ("c", "close"), ("v", "volume"),
    )
    arrays = []
    for short_key, long_key in aliases:
        values = payload.get(short_key)
        if not isinstance(values, list):
            values = payload.get(long_key)
        if not isinstance(values, list):
            return []
        arrays.append(values)
    if len({len(a) for a in arrays}) != 1:
        return []
    rows = []
    for t, o, h, low, c, v in zip(*arrays):
        normalized = normalize_ohlcv([{"time": t, "open": o, "high": h, "low": low, "close": c, "volume": v}])
        if normalized and normalized[0]["time"] + interval_seconds <= now_ts:
            rows.append(normalized[0])
    return normalize_ohlcv(rows)


def aggregate_candles(candles, interval_seconds=900):
    rows = normalize_ohlcv(candles)
    buckets = {}
    for row in rows:
        key = int(row["time"]) // interval_seconds * interval_seconds
        group = buckets.setdefault(key, {
            "time": key, "open": row["open"], "high": row["high"],
            "low": row["low"], "close": row["close"], "volume": 0.0,
            "times": [],
        })
        group["high"] = max(group["high"], row["high"])
        group["low"] = min(group["low"], row["low"])
        group["close"] = row["close"]
        group["volume"] += row["volume"]
        group["times"].append(int(row["time"]))
    expected = interval_seconds // 300
    result = []
    for key, group in sorted(buckets.items()):
        expected_times = [key + offset * 300 for offset in range(expected)]
        # Every expected 5m slot must exist; partial buckets are discarded.
        if group["times"] != expected_times:
            continue
        result.append({k: group[k] for k in ("time", "open", "high", "low", "close", "volume")})
    return result


def _ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    result = statistics.fmean(values[:period])
    for value in values[period:]:
        result = alpha * value + (1 - alpha) * result
    return result


def _ema_series(values, period):
    """Return EMA values in one pass, using the same SMA seed as _ema."""
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1)
    result = statistics.fmean(values[:period])
    series = [None] * (period - 1) + [result]
    for value in values[period:]:
        result = alpha * value + (1 - alpha) * result
        series.append(result)
    return series


def _rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    avg_gain, avg_loss = statistics.fmean(gains[:period]), statistics.fmean(losses[:period])
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def calculate_features(candles, expected_interval_seconds=None):
    rows = normalize_ohlcv(candles)
    # Indicators assume equally spaced observations. Use only the uninterrupted
    # suffix so a missing API candle cannot silently stretch a 5m/15m indicator.
    if expected_interval_seconds and rows:
        # Keep the entire sequence when no gap exists; after a gap, retain
        # only the uninterrupted suffix beginning immediately after that gap.
        suffix_start = 0
        for index in range(len(rows) - 1, 0, -1):
            if rows[index]["time"] - rows[index - 1]["time"] != expected_interval_seconds:
                suffix_start = index
                break
        rows = rows[suffix_start:]
    if len(rows) < 60:
        return {"status": "insufficient_data", "candles": len(rows)}
    closes = [r["close"] for r in rows]
    volumes = [r["volume"] for r in rows]
    ema12_series = _ema_series(closes, 12)
    ema26_series = _ema_series(closes, 26)
    macd_values = [
        ema12_series[index] - ema26_series[index]
        for index in range(25, len(closes))
    ]
    signal = _ema(macd_values, 9) if len(macd_values) >= 9 else None
    tr = [max(rows[i]["high"] - rows[i]["low"], abs(rows[i]["high"] - rows[i-1]["close"]), abs(rows[i]["low"] - rows[i-1]["close"])) for i in range(1, len(rows))]
    atr = statistics.fmean(tr[-14:]) if len(tr) >= 14 else None
    baseline = statistics.median(volumes[-21:-1]) if len(volumes) >= 21 else 0
    return {
        "status": "ok", "candle_time": int(rows[-1]["time"]), "close": closes[-1],
        "last_change_percent": round((closes[-1] / closes[-2] - 1) * 100, 4),
        "ema20": _ema(closes, 20), "ema50": _ema(closes, 50),
        "rsi14": round(_rsi(closes), 3) if _rsi(closes) is not None else None,
        "macd_hist": macd_values[-1] - signal if signal is not None else None,
        "atr14": atr, "rvol20": volumes[-1] / baseline if baseline > 0 else None,
        "market_structure": classify_market_structure(rows[-20:]),
        "recent_candles": rows[-20:],
    }


def evaluate_early_setup(five, fifteen, hourly=None, four_hour=None, live_price=None, price_wave=None, live_hourly=None):
    """Two-stage research signal: WATCH first, BUY only with 1h/4h confirmation."""
    if five.get("status") != "ok" or fifteen.get("status") != "ok":
        return {"stage": "unknown", "reasons": ["داده کافی نیست"]}

    reasons = []
    five_structure = five.get("market_structure", {}).get("status")
    fifteen_structure = fifteen.get("market_structure", {}).get("status")

    # Early watch is intentionally less restrictive than a confirmed entry.
    if five_structure in ("downtrend", "range", "insufficient_data"):
        reasons.append("ساختار ۵دقیقه‌ای هنوز نشانه صعود معتبر ندارد")
    if fifteen_structure == "downtrend":
        reasons.append("ساختار ۱۵دقیقه‌ای نزولی است")
    if not (five.get("ema20") and five.get("ema50") and five["ema20"] > five["ema50"]):
        reasons.append("EMA۲۰ هنوز بالاتر از EMA۵۰ نیست")
    if five.get("macd_hist") is None or five["macd_hist"] <= 0:
        reasons.append("شتاب MACD هنوز مثبت نشده")
    rsi = five.get("rsi14")
    if rsi is None or not 48 <= rsi <= 70:
        reasons.append("RSI خارج از محدوده مناسب شکل‌گیری است")
    if five.get("rvol20") is None or five["rvol20"] < 1.1:
        reasons.append("حجم نسبی هنوز تقویت نشده")
    atr, ema20, close = five.get("atr14"), five.get("ema20"), five.get("close")
    if not atr or not ema20 or not close or (close - ema20) / atr > 2.5:
        reasons.append("قیمت بیش از حد از EMA۲۰ فاصله گرفته است")

    wave_recovery = (
        isinstance(price_wave, dict)
        and bool(price_wave.get("correction_recovery"))
    )
    # Strong ongoing upside momentum is alertable before a full entry setup.
    fast_momentum = (price_wave.get("fast_momentum") or {}) if isinstance(price_wave, dict) else {}
    fast_impulse = bool(fast_momentum.get("early_impulse"))
    wave_momentum = (
        isinstance(price_wave, dict)
        and (bool(price_wave.get("triggers")) or fast_impulse)
    )
    # A rise-pullback-early-recovery pattern may enter the internal watchlist
    # while momentum indicators catch up, but it cannot bypass hard safety filters.
    hard_wave_block = (
        five_structure in ("downtrend", "range", "insufficient_data")
        or fifteen_structure == "downtrend"
        or rsi is None or rsi < 38 or rsi > 75
        or bool(atr and ema20 and close and (close - ema20) / atr > 2.5)
    )
    momentum_hard_block = (
        five_structure == "downtrend"
        or fifteen_structure == "downtrend"
        or rsi is None or rsi < 30 or rsi > 95
        or bool(atr and ema20 and close and (close - ema20) / atr > 5.0)
    )
    if reasons:
        if wave_momentum and not momentum_hard_block:
            # First pass: retain the candidate and request higher timeframes.
            # Second pass: continue below using the returned 1h/4h datasets.
            if not (
                isinstance(hourly, dict) and hourly.get("status") == "ok"
                and isinstance(four_hour, dict) and four_hour.get("status") == "ok"
            ):
                return {
                    "stage": "forming",
                    "wave_pattern": "strong_upward_momentum",
                    "reasons": [
                        "شتاب صعودی قابل‌توجه شناسایی شد؛ در حال بررسی تداوم روند",
                        *(price_wave.get("triggers") or [])[:3],
                        *reasons[:2],
                    ],
                }
        elif wave_recovery and not hard_wave_block:
            return {
                "stage": "forming",
                "wave_pattern": "correction_recovery",
                "reasons": [
                    "الگوی رشد، اصلاح کنترل‌شده و شروع بازگشت شناسایی شد؛ هنوز تأیید ورود نیست",
                    *reasons[:3],
                ],
            }
        else:
            return {"stage": "not_ready", "reasons": reasons}

    watch = {
        "stage": "forming",
        "reasons": [
            "الگوی اصلاح و شروع بازگشت تأیید اولیه شد؛ هنوز سیگنال خرید نیست"
            if wave_recovery else
            "نشانه‌های اولیه حرکت در ۵/۱۵ دقیقه؛ هنوز تأیید خرید نیست"
        ],
    }

    # Never promote to a buy without both higher-timeframe datasets.
    if not isinstance(hourly, dict) or not isinstance(four_hour, dict):
        watch["reasons"].append("تأیید تایم‌فریم‌های ۱ و ۴ ساعت دریافت نشده")
        return watch
    if hourly.get("status") != "ok" or four_hour.get("status") != "ok":
        watch["reasons"].append("داده کافی برای تأیید ۱ و ۴ ساعت وجود ندارد")
        return watch

    if five_structure != "uptrend" or fifteen_structure != "uptrend":
        watch["reasons"].append("ساختار هر دو تایم‌فریم کوتاه‌مدت هنوز صعودیِ کامل نیست")
        return watch
    hourly_structure = hourly.get("market_structure", {}).get("status")
    four_hour_structure = four_hour.get("market_structure", {}).get("status")
    last_closed_hour = (hourly.get("recent_candles") or [])[-1:]
    last_closed_hour = last_closed_hour[0] if last_closed_hour else {}
    last_closed_hour_bullish = (
        _num(last_closed_hour.get("close")) is not None
        and _num(last_closed_hour.get("open")) is not None
        and _num(last_closed_hour.get("close")) > _num(last_closed_hour.get("open"))
    )
    live_hour_open = _num(live_hourly.get("open")) if isinstance(live_hourly, dict) else None
    live_hour_time = _num(live_hourly.get("time")) if isinstance(live_hourly, dict) else None
    closed_hour_time = _num(last_closed_hour.get("time"))
    live_hour_fresh = (
        live_hour_time is not None and closed_hour_time is not None
        and live_hour_time > closed_hour_time
    )
    last_hour_close = _num(last_closed_hour.get("close"))
    live_hour_gap_ok = bool(
        live_hour_open and last_hour_close
        and abs(live_hour_open / last_hour_close - 1.0) <= 0.02
    )
    live_hourly_bullish = bool(
        live_hour_open and live_price is not None and _num(live_price) is not None
        and _num(live_price) > live_hour_open
        and last_closed_hour_bullish and live_hour_fresh and live_hour_gap_ok
    )
    hourly_context_up = hourly_structure == "uptrend" or live_hourly_bullish
    four_hour_not_downtrend = four_hour_structure != "downtrend"

    # Notify on an active rising trend before the stricter BUY confirmation.
    if wave_momentum:
        if (
            hourly_context_up
            and five_structure == "uptrend"
            and fifteen_structure == "uptrend"
            and four_hour_not_downtrend
            and 30 <= (rsi or 0) <= 95
        ):
            # A bullish forming hourly candle is provisional context; do not
            # compare its live price to the stale previous-hour close.
            if live_price is not None and not live_hourly_bullish:
                try:
                    live = float(live_price)
                    reference = float(hourly.get("close"))
                    divergence = (live / reference - 1) * 100 if reference > 0 else 999
                except (TypeError, ValueError):
                    divergence = 999
                if abs(divergence) > 3.0:
                    watch["reasons"].append("قیمت لحظه‌ای بیش از حد از مرجع کندل یک‌ساعته فاصله گرفته")
                    return watch
            return {
                "stage": "momentum_alert",
                "wave_pattern": "strong_upward_momentum",
                "entry_context": {
                    "five_minute_uptrend": five_structure == "uptrend",
                    "fifteen_minute_uptrend": fifteen_structure == "uptrend",
                    "hourly_context_up": hourly_context_up,
                    "hourly_live_bullish": live_hourly_bullish,
                    "four_hour_not_downtrend": four_hour_not_downtrend,
                    "fast_impulse": fast_impulse,
                    "volume_demand_confirmed": fast_momentum.get("volume_demand_confirmed") is True,
                },
                "reasons": [
                    "روند کوتاه‌مدت صعودی و زمینه یک‌ساعته صعودی تأیید اولیه شد؛ ورود انفجاری هنوز به کنترل ریسک نیاز دارد",
                    *(price_wave.get("triggers") or [])[:4],
                    *(fast_momentum.get("corroboration") or [])[:2],
                ],
            }

    if hourly_structure != "uptrend":
        watch["reasons"].append("روند یک‌ساعته صعودی تأیید نشده")
        return watch
    if four_hour.get("market_structure", {}).get("status") != "uptrend":
        watch["reasons"].append("روند چهارساعته صعودی تأیید نشده")
        return watch
    if five.get("rsi14", 0) > 68 or five.get("rvol20", 0) < 1.2:
        watch["reasons"].append("شتاب یا حجم برای تأیید خرید کافی نیست")
        return watch

    # Closed hourly candles can lag the live market materially. Never confirm
    # a buy while the live quote is more than 2% away from that closed reference.
    if live_price is not None:
        try:
            live = float(live_price)
            hourly_close = float(hourly.get("close"))
        except (TypeError, ValueError):
            live = hourly_close = 0.0
        if live <= 0 or hourly_close <= 0:
            watch["reasons"].append("قیمت لحظه‌ای یا قیمت کندل یک‌ساعته معتبر نیست")
            return watch
        divergence = (live / hourly_close - 1) * 100
        if abs(divergence) > 2.0:
            watch["reasons"].append(
                f"اختلاف قیمت لحظه‌ای با آخرین کندل بسته‌شده یک‌ساعته {divergence:+.2f}٪ است؛ تأیید خرید متوقف شد"
            )
            return watch

    return {
        "stage": "buy_confirmed",
        "reasons": ["ساختار ۵/۱۵ دقیقه و زمینه ۱/۴ ساعت هم‌جهت صعودی است"],
    }


def analyze_price_wave(candles):
    """Measure closed-candle momentum and detect a rise-pullback-recovery wave."""
    rows = normalize_ohlcv(candles)
    if len(rows) < 13:
        return {"stage": "insufficient_data", "changes": {}, "hourly_changes": [], "correction_recovery": False, "triggers": []}

    # Do not calculate across missing 5-minute bars; gaps distort elapsed windows.
    changes = {}
    last = rows[-1]
    for hours in (1, 2, 3, 4, 6):
        bars = hours * 12
        window = rows[-(bars + 1):]
        if len(window) != bars + 1:
            continue
        if any(window[n]["time"] - window[n - 1]["time"] != 300 for n in range(1, len(window))):
            continue
        start = window[0]["close"]
        changes[f"{hours}h"] = round((last["close"] / start - 1) * 100, 3) if start > 0 else None

    # Compare four consecutive one-hour close-to-close returns.
    hourly_changes = []
    last_49 = rows[-49:]
    if len(last_49) == 49 and all(
        last_49[n]["time"] - last_49[n - 1]["time"] == 300 for n in range(1, 49)
    ):
        closes = [last_49[n]["close"] for n in (0, 12, 24, 36, 48)]
        hourly_changes = [
            round((closes[n] / closes[n - 1] - 1) * 100, 3)
            for n in range(1, len(closes))
        ]

    # الگوی موردنظر: یک موج رشد ساعتی، سپس اصلاح کنترل‌شده،
    # و در آخرین ساعت نشانه شروع بازگشت؛ لازم نیست رشد بعدی کامل شده باشد.
    impulse_then_correction = (
        len(hourly_changes) == 4
        and any(
            hourly_changes[impulse] >= 2.0
            and any(
                -4.5 <= hourly_changes[correction] <= -1.5
                for correction in range(impulse + 1, 3)
            )
            for impulse in range(3)
        )
    )
    correction_recovery = (
        impulse_then_correction
        and hourly_changes[-1] >= 0.3
        and changes.get("4h", 0) >= 0.5
    )

    triggers = []
    # Earlier thresholds surface a sustained climb before it becomes a late 5-10% chase.
    thresholds = {"1h": 2.5, "2h": 3.5, "3h": 4.5, "4h": 5.5, "6h": 7.5}
    for window, threshold in thresholds.items():
        value = changes.get(window)
        if value is not None and value >= threshold:
            triggers.append(f"{window} +{value:.2f}%")
    if correction_recovery:
        triggers.append("رشد ساعتی، اصلاح کنترل‌شده و شروع بازگشت (اصلاح ساعتی)")

    return {
        "stage": "surge" if triggers else "quiet",
        "changes": changes,
        "hourly_changes": hourly_changes,
        "correction_recovery": correction_recovery,
        "triggers": triggers,
    }
