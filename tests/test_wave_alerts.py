import unittest

from virtual_trader.fast_momentum import analyze_fast_momentum
from virtual_trader.wave_alerts import classify_wave_alert


def analysis(*, h1=0.0, h2=0.0, h3=0.0, d1=0.0, d2=0.0,
             price=100.0, stage="forming", fast=None,
             r4=4.5, r6=5.5, hourly_structure="uptrend",
             four_hour_structure="uptrend"):
    return {
        "short_wave": {
            "changes": {"1h": h1, "2h": h2, "3h": h3},
            "fast_momentum": {"volume_demand_confirmed": True, **(fast or {})},
        },
        "long_wave": {"windows": {
            "24h": {"available": True, "change_percent": d1},
            "48h": {"available": True, "change_percent": d2},
        }},
        "timeframes": {
            "5m": {"close": price},
            "1h": {"status": "ok", "market_structure": {"status": hourly_structure}},
            "4h": {"status": "ok", "market_structure": {"status": four_hour_structure}},
        },
        "explosive_momentum": {"returns": {"240m": r4, "360m": r6}},
        "setup": {"stage": stage},
    }


def candles_with_impulse(count=30):
    rows = []
    price = 100.0
    for index in range(count):
        # Quiet baseline, then a short, volume-supported upward impulse.
        change = 0.001 if index < count - 3 else 0.009
        open_price = price
        price *= 1 + change
        rows.append({
            "time": 300 * (index + 1),
            "open": open_price,
            "high": price * 1.001,
            "low": open_price * 0.999,
            "close": price,
            "volume": 100.0 if index < count - 1 else 180.0,
        })
    return rows


class WaveAlertTests(unittest.TestCase):
    def test_fast_momentum_detects_sub_hour_impulse_with_volume(self):
        result = analyze_fast_momentum(candles_with_impulse())
        self.assertTrue(result["early_impulse"])
        self.assertGreaterEqual(result["rvol5m"], 1.35)
        self.assertIn("15m", result["windows"])

    def test_fast_impulse_alerts_before_hourly_threshold(self):
        fast = {
            "early_impulse": True,
            "windows": {"5m": 0.6, "10m": 0.8, "15m": 1.2, "30m": 1.4},
            "rvol5m": 1.8,
            "corroboration": ["افزایش حجم"],
        }
        result = classify_wave_alert("UOMAIRT", analysis(price=100, fast=fast), now=1000)
        self.assertEqual(result["alert"]["type"], "wave_start")
        self.assertIn("5m +0.60٪", result["alert"]["message"])

    def test_large_existing_move_is_not_mislabelled_early(self):
        fast = {"early_impulse": True, "windows": {"5m": 0.8}, "corroboration": ["افزایش حجم"]}
        result = classify_wave_alert(
            "UOMAIRT", analysis(h1=20, h2=74, price=174, fast=fast), now=1000
        )
        self.assertEqual(result["alert"]["type"], "wave_acceleration_late")
        self.assertIn("ورود دیرهنگام", result["alert"]["message"])

    def test_six_hour_explosive_move_triggers_late_alert_without_short_hourly_signal(self):
        snapshot = analysis(price=130.0)
        snapshot["explosive_momentum"] = {
            "returns": {"240m": 10.0, "300m": 15.0, "360m": 27.0}
        }
        result = classify_wave_alert("PONSIRT", snapshot, now=1000)
        self.assertEqual(result["alert"]["type"], "wave_acceleration_late")
        self.assertIn("6h +27.00٪", result["alert"]["message"])
        self.assertIn("تأیید خرید نیست", result["alert"]["message"])

    def test_hourly_gain_alone_does_not_trigger_early_wave(self):
        result = classify_wave_alert("PONSIRT", analysis(h1=2.6), now=1000)
        self.assertIsNone(result["alert"])

    def test_confirmed_fast_wave_alert_is_early_and_not_buy_confirmation(self):
        fast = {
            "early_impulse": True,
            "windows": {"5m": 0.5, "10m": 1.1, "15m": 2.2, "30m": 2.8, "60m": 3.5},
            "rvol5m": 1.8,
            "corroboration": ["افزایش پیوسته حجم"],
        }
        result = classify_wave_alert("PONSIRT", analysis(price=100, fast=fast), now=1000)
        self.assertEqual(result["alert"]["type"], "wave_start")
        self.assertIn("تأیید خرید نیست", result["alert"]["message"])
        self.assertEqual(result["state"]["start_price"], 100.0)

    def test_repeated_start_is_suppressed(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2}, "corroboration": ["حجم"]}
        first = classify_wave_alert("PONSIRT", analysis(fast=fast), now=1000)
        second = classify_wave_alert("PONSIRT", analysis(fast=fast),
                                     first["state"], now=1100)
        self.assertIsNone(second["alert"])
        self.assertEqual(second["state"]["start_time"], 1000)

    def test_correction_keeps_wave_reference_until_invalidation(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2}, "corroboration": ["حجم"]}
        first = classify_wave_alert("PONSIRT", analysis(fast=fast), now=1000)
        correction = classify_wave_alert("PONSIRT", analysis(h1=-1.0, price=98),
                                         first["state"], now=2000)
        self.assertTrue(correction["state"]["active"])
        self.assertEqual(correction["state"]["start_price"], 100.0)
        invalid = classify_wave_alert("PONSIRT", analysis(h1=-2, price=96),
                                      correction["state"], now=3000)
        self.assertEqual(invalid["alert"]["type"], "wave_invalidated")

    def test_strengthening_has_cooldown_and_separate_entry_event(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2}, "corroboration": ["حجم"]}
        first = classify_wave_alert("PONSIRT", analysis(fast=fast), now=1000)
        stronger = classify_wave_alert(
            "PONSIRT", analysis(h1=3.0, h2=3.6, h3=4.6, d1=3.0, d2=4.0),
            first["state"], now=14000,
        )
        self.assertEqual(stronger["alert"]["type"], "wave_strengthening")
        entry = classify_wave_alert(
            "PONSIRT", analysis(h1=3.0, h2=3.6, h3=4.6, d1=3.0, d2=4.0,
                                stage="buy_confirmed"),
            stronger["state"], now=15000,
        )
        self.assertEqual(entry["alert"]["type"], "entry_candidate")


    def test_short_impulse_is_suppressed_when_four_and_six_hour_context_is_weak(self):
        fast = {
            "early_impulse": True,
            "windows": {"5m": 0.6, "10m": 0.8, "15m": 1.2, "30m": 1.4},
            "rvol5m": 1.8,
            "corroboration": ["افزایش حجم"],
        }
        cases = (
            analysis(fast=fast, r4=-1.57, r6=-0.24),
            analysis(fast=fast, r4=7.80, r6=-12.83),
            analysis(fast=fast, r4=0.14, r6=1.09),
            analysis(fast=fast, r4=0.09, r6=1.44),
            analysis(fast=fast, r4=0.00, r6=2.10),
            analysis(fast=fast, r4=2.06, r6=2.21),
        )
        for snapshot in cases:
            result = classify_wave_alert("TESTIRT", snapshot, now=1000)
            self.assertIsNone(result["alert"])
            self.assertFalse(result["state"].get("active", False))

    def test_short_impulse_is_suppressed_without_both_higher_timeframe_uptrends(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "rvol5m": 1.8, "corroboration": ["افزایش حجم"]}
        snapshot = analysis(fast=fast, hourly_structure="uptrend",
                            four_hour_structure="mixed")
        result = classify_wave_alert("TESTIRT", snapshot, now=1000)
        self.assertIsNone(result["alert"])

    def test_short_impulse_is_suppressed_without_buying_volume_confirmation(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "rvol5m": 1.8, "corroboration": ["حجم بالا"],
                "volume_demand_confirmed": False}
        snapshot = analysis(fast=fast)
        result = classify_wave_alert("TESTIRT", snapshot, now=1000)
        self.assertIsNone(result["alert"])

    def test_only_irt_symbols_are_allowed(self):
        with self.assertRaises(ValueError):
            classify_wave_alert("BTCUSDT", analysis(h1=2.6), now=1000)


    def test_reported_atirt_false_alert_is_rejected_with_exact_observed_returns(self):
        # Regression fixture from the reported alert:
        # short windows were green and RVOL was 8.74x, while 4h/6h context
        # remained materially negative. A volume spike must not override trend.
        fast = {
            "early_impulse": True,
            "windows": {
                "5m": 1.91, "10m": 2.12, "15m": 2.29, "30m": 2.43,
            },
            "rvol5m": 8.74,
            "volume_demand_confirmed": True,
            "corroboration": ["افزایش حجم"],
        }
        snapshot = analysis(
            price=18745.0,
            fast=fast,
            r4=-3.88,
            r6=-3.43,
        )
        result = classify_wave_alert("ATIRT", snapshot, now=1000)
        self.assertIsNone(result["alert"])
        self.assertFalse(result["state"].get("active", False))
        self.assertIn(
            "افت خالص ۶ ساعت اخیر نشان‌دهنده ریسک بالای برگشت است",
            result["state"]["last_quality_rejections"],
        )


if __name__ == "__main__":
    unittest.main()
