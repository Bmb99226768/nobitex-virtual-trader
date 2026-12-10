"""تشخیص ساختار روند و ساخت نمودار کندل‌استیک سبک، بدون وابستگی خارجی."""

from __future__ import annotations

import math
import statistics
import struct
import zlib
from typing import Iterable


def _finite_positive(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def normalize_candles(candles: Iterable[dict], limit: int = 20):
    """اعتبارسنجی OHLCV و برگرداندن آخرین کندل‌ها به ترتیب زمانی."""
    rows = []
    for item in candles or []:
        if not isinstance(item, dict):
            continue
        values = {key: _finite_positive(item.get(key)) for key in ("open", "high", "low", "close")}
        if any(value is None for value in values.values()):
            continue
        volume = item.get("volume", 0)
        try:
            volume = float(volume)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(volume) or volume < 0:
            continue
        if values["high"] < max(values["open"], values["close"], values["low"]):
            continue
        if values["low"] > min(values["open"], values["close"], values["high"]):
            continue
        rows.append({**values, "volume": volume, "time": item.get("time")})
    rows.sort(key=lambda row: row["time"] if row["time"] is not None else 0)
    return rows[-max(1, int(limit)):]



def last_20_closed_tehran_hourly_candles(candles, now_epoch=None):
    """آخرین ۲۰ کندل یک‌ساعته بسته‌شده بر اساس مرز ساعت رسمی بازار نوبیتکس (Asia/Tehran)."""
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tehran = ZoneInfo("Asia/Tehran")
    now_epoch = int(time.time()) if now_epoch is None else int(now_epoch)
    current_hour_local = datetime.fromtimestamp(now_epoch, tz=tehran).replace(
        minute=0, second=0, microsecond=0
    )
    current_hour_open = int(current_hour_local.timestamp())
    last_closed_hour_open = current_hour_open - 3600
    first_hour_open = last_closed_hour_open - 19 * 3600

    rows = normalize_candles(candles, limit=500)
    by_hour = {}
    for row in rows:
        try:
            timestamp = int(row["time"])
            local_time = datetime.fromtimestamp(timestamp, tz=tehran)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        # نوبیتکس کندل‌های ساعتی را بر مبنای ساعت Asia/Tehran زمان‌بندی می‌کند؛
        # در نتیجه timestamp آن‌ها الزاماً مضرب ۳۶۰۰ در UTC نیست.
        if local_time.minute != 0 or local_time.second != 0:
            continue
        if first_hour_open <= timestamp <= last_closed_hour_open:
            by_hour[timestamp] = row

    expected = range(first_hour_open, last_closed_hour_open + 1, 3600)
    return [by_hour[timestamp] for timestamp in expected if timestamp in by_hour]

def _regression_slope(values):
    count = len(values)
    if count < 2:
        return 0.0
    x_mean = (count - 1) / 2
    y_mean = statistics.fmean(values)
    denominator = sum((i - x_mean) ** 2 for i in range(count))
    if denominator <= 0 or y_mean <= 0:
        return 0.0
    numerator = sum((i - x_mean) * (value - y_mean) for i, value in enumerate(values))
    return numerator / denominator / y_mean * 100.0


def classify_market_structure(candles):
    """
    طبقه‌بندی ۲۰ کندل بسته‌شده: range / uptrend / downtrend / mixed.
    این تابع فیلتر ساختار است و به‌تنهایی مجوز خرید صادر نمی‌کند.
    """
    rows = normalize_candles(candles, 20)
    if len(rows) < 16:
        return {
            "status": "insufficient_data",
            "label_fa": "داده ناکافی",
            "confidence": 0.0,
            "candles_used": len(rows),
            "reason_fa": "برای تشخیص ساختار، حداقل ۱۶ کندل معتبر لازم است.",
        }

    closes = [row["close"] for row in rows]
    highs = [row["high"] for row in rows]
    lows = [row["low"] for row in rows]
    volumes = [row["volume"] for row in rows]

    first_half = rows[: len(rows) // 2]
    second_half = rows[len(rows) // 2 :]
    first_low = statistics.median(row["low"] for row in first_half)
    second_low = statistics.median(row["low"] for row in second_half)
    first_high = statistics.median(row["high"] for row in first_half)
    second_high = statistics.median(row["high"] for row in second_half)

    net_change = (closes[-1] / closes[0] - 1.0) * 100.0
    path = sum(abs(closes[i] / closes[i - 1] - 1.0) for i in range(1, len(closes)))
    efficiency = abs(closes[-1] / closes[0] - 1.0) / path if path > 0 else 0.0
    range_width = (max(highs) - min(lows)) / statistics.median(closes) * 100.0
    slope_total = _regression_slope(closes) * (len(closes) - 1)
    low_shift = (second_low / first_low - 1.0) * 100.0
    high_shift = (second_high / first_high - 1.0) * 100.0

    recent_volume = statistics.fmean(volumes[-3:])
    baseline_volume = statistics.fmean(volumes[-13:-3]) if len(volumes) >= 13 else 0.0
    volume_ratio = recent_volume / baseline_volume if baseline_volume > 0 else None

    # نوسان رفت‌وبرگشتی با جابه‌جایی خالص کم، روند صعودی محسوب نمی‌شود.
    is_range = (
        abs(net_change) <= 1.8
        and efficiency <= 0.32
        and range_width <= 8.0
        and abs(slope_total) <= 1.8
    )

    is_uptrend = (
        net_change >= 1.2
        and slope_total >= 1.0
        and efficiency >= 0.22
        and low_shift >= 0.20
        and high_shift >= -0.15
    )
    is_downtrend = (
        net_change <= -1.2
        and slope_total <= -1.0
        and efficiency >= 0.22
        and low_shift <= -0.20
        and high_shift <= 0.15
    )

    if is_range:
        status, label = "range", "رنج / خنثی"
        confidence = min(0.95, 0.55 + (1.8 - abs(net_change)) / 5 + (0.32 - efficiency))
        reason = "حرکت خالص و شیب روند ضعیف است؛ نوسان رفت‌وبرگشتی غالب است."
    elif is_uptrend:
        status, label = "uptrend", "روند صعودی"
        confidence = min(0.95, 0.50 + min(net_change, 5) / 20 + min(max(low_shift, 0), 3) / 15 + efficiency / 4)
        reason = "شیب قیمت مثبت است و کف‌های نیمه دوم بالاتر قرار گرفته‌اند."
    elif is_downtrend:
        status, label = "downtrend", "روند نزولی"
        confidence = min(0.95, 0.50 + min(abs(net_change), 5) / 20 + min(abs(min(low_shift, 0)), 3) / 15 + efficiency / 4)
        reason = "شیب قیمت منفی است و ساختار سقف/کف‌ها ضعیف شده است."
    else:
        status, label = "mixed", "ساختار مختلط / نامشخص"
        confidence = 0.35
        reason = "جهت و ساختار قیمت هنوز برای تشخیص روند معتبر هم‌جهت نیستند."

    return {
        "status": status,
        "label_fa": label,
        "confidence": round(confidence, 3),
        "candles_used": len(rows),
        "net_change_percent": round(net_change, 3),
        "slope_total_percent": round(slope_total, 3),
        "efficiency_ratio": round(efficiency, 3),
        "range_width_percent": round(range_width, 3),
        "higher_low_shift_percent": round(low_shift, 3),
        "higher_high_shift_percent": round(high_shift, 3),
        "volume_ratio_recent": round(volume_ratio, 3) if volume_ratio is not None else None,
        "reason_fa": reason,
    }


# PNG renderer uses only Python's standard library so GitHub Actions needs no plotting package.
def _png_chunk(kind, payload):
    data = kind + payload
    return struct.pack("!I", len(payload)) + data + struct.pack("!I", zlib.crc32(data) & 0xFFFFFFFF)


def render_candlestick_png(candles, width=900, height=440):
    """تولید تصویر PNG از ۲۰ کندل واقعی؛ بدنه، سایه و شبکه قیمت."""
    rows = normalize_candles(candles, 20)
    if len(rows) < 2:
        raise ValueError("برای رسم نمودار حداقل دو کندل معتبر لازم است.")

    width = max(420, int(width))
    height = max(260, int(height))
    background = (18, 24, 33)
    grid = (48, 58, 72)
    text_color = (190, 200, 212)
    green = (35, 190, 120)
    red = (235, 82, 82)
    pixels = bytearray(background * (width * height))

    def put_pixel(x, y, color):
        if 0 <= x < width and 0 <= y < height:
            offset = (y * width + x) * 3
            pixels[offset:offset + 3] = bytes(color)

    def line(x1, y1, x2, y2, color):
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        sx = 1 if x1 < x2 else -1
        sy = 1 if y1 < y2 else -1
        error = dx - dy
        while True:
            put_pixel(x1, y1, color)
            if x1 == x2 and y1 == y2:
                break
            twice = 2 * error
            if twice > -dy:
                error -= dy
                x1 += sx
            if twice < dx:
                error += dx
                y1 += sy

    margin_left, margin_right, margin_top, margin_bottom = 48, 24, 28, 38
    plot_w = width - margin_left - margin_right
    plot_h = height - margin_top - margin_bottom
    min_price = min(row["low"] for row in rows)
    max_price = max(row["high"] for row in rows)
    padding = max((max_price - min_price) * 0.08, max_price * 0.001)
    low_bound, high_bound = min_price - padding, max_price + padding
    span = high_bound - low_bound

    def y_of(price):
        return int(margin_top + (high_bound - price) / span * plot_h)

    for step in range(5):
        y = margin_top + int(step * plot_h / 4)
        line(margin_left, y, width - margin_right, y, grid)

    slot = plot_w / len(rows)
    body_w = max(5, int(slot * 0.56))
    for index, row in enumerate(rows):
        center = int(margin_left + (index + 0.5) * slot)
        color = green if row["close"] >= row["open"] else red
        line(center, y_of(row["high"]), center, y_of(row["low"]), color)
        top = min(y_of(row["open"]), y_of(row["close"]))
        bottom = max(y_of(row["open"]), y_of(row["close"]))
        if bottom - top < 2:
            bottom = top + 2
        for x in range(center - body_w // 2, center + (body_w + 1) // 2):
            line(x, top, x, bottom, color)

    # Tiny bitmap-free labels: baseline and endpoints are represented by chart geometry.
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # PNG filter: None
        start = y * width * 3
        raw.extend(pixels[start:start + width * 3])

    header = struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _png_chunk(b"IEND", b"")
    )
