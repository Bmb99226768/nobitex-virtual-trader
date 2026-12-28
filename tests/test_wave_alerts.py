import unittest

from virtual_trader.fast_momentum import analyze_fast_momentum
from virtual_trader.wave_alerts import classify_wave_alert


def analysis(*, h1=0.0, h2=0.0, h3=0.0, d1=0.0, d2=0.0,
             price=100.0, stage="forming", fast=None):
    return {
        "short_wave": {
            "changes": {"1h": h1, "2h": h2, "3h": h3},
            "fast_momentum": fast or {},
        },
        "long_wave": {"windows": {
            "24h": {"available": True, "change_percent": d1},
            "48h": {"available": True, "change_percent": d2},
        }},
        "timeframes": {"5m": {"close": price}},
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
        self.assertIsNone(invalid["alert"])
        self.assertFalse(invalid["state"]["active"])

    def test_strengthening_has_cooldown_and_separate_entry_event(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2}, "corroboration": ["حجم"]}
        first = classify_wave_alert("PONSIRT", analysis(fast=fast), now=1000)
        stronger = classify_wave_alert(
            "PONSIRT", analysis(h1=3.0, h2=3.6, h3=4.6, d1=3.0, d2=4.0),
            first["state"], now=14000, max_watch_seconds=43200,
        )
        self.assertEqual(stronger["alert"]["type"], "wave_strengthening")
        weaker = classify_wave_alert(
            "PONSIRT", analysis(h1=-1.0, price=99.0),
            stronger["state"], now=28000, max_watch_seconds=43200,
        )
        self.assertIsNone(weaker["alert"])
        self.assertEqual(weaker["state"]["last_stage"], "weakening")
        entry = classify_wave_alert(
            "PONSIRT", analysis(h1=3.0, h2=3.6, h3=4.6, d1=3.0, d2=4.0,
                                stage="buy_confirmed"),
            stronger["state"], now=15000, max_watch_seconds=43200,
        )
        self.assertEqual(entry["alert"]["type"], "entry_candidate")

    def test_wave_progress_alert_uses_original_detection_price_and_milestones(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "corroboration": ["حجم"]}
        first = classify_wave_alert("HOMEIRT", analysis(price=900, fast=fast), now=1000)
        progress = classify_wave_alert(
            "HOMEIRT", analysis(price=1035), first["state"], now=1100
        )
        self.assertEqual(progress["alert"]["type"], "wave_progress")
        self.assertIn("رشد از زمان تشخیص: +15.00٪", progress["alert"]["message"])
        self.assertEqual(progress["state"]["start_price"], 900.0)
        self.assertEqual(progress["state"]["notified_return_milestones"], [3, 6, 10, 15])

    def test_active_wave_sends_periodic_update_after_three_hours(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "corroboration": ["حجم"]}
        first = classify_wave_alert("HOMEIRT", analysis(price=900, fast=fast), now=1000)
        update = classify_wave_alert(
            "HOMEIRT", analysis(price=920), first["state"], now=11800
        )
        self.assertEqual(update["alert"]["type"], "wave_periodic_update")
        self.assertIn("+2.22٪", update["alert"]["message"])


    def test_intraday_wave_expires_after_six_hours(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "corroboration": ["حجم"]}
        first = classify_wave_alert("CFGIRT", analysis(price=100, fast=fast), now=1000)
        expired = classify_wave_alert(
            "CFGIRT", analysis(price=112), first["state"], now=1000 + 21600
        )
        self.assertFalse(expired["state"]["active"])
        self.assertEqual(expired["state"]["last_stage"], "expired_time")
        self.assertEqual(expired["alert"]["type"], "wave_expired")
        self.assertIn("6 ساعت", expired["alert"]["message"])

    def test_expired_wave_does_not_restart_during_rearm_cooldown(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "corroboration": ["حجم"]}
        first = classify_wave_alert("CFGIRT", analysis(price=100, fast=fast), now=1000)
        expired = classify_wave_alert(
            "CFGIRT", analysis(price=112), first["state"], now=1000 + 21600
        )
        again = classify_wave_alert(
            "CFGIRT", analysis(price=113, fast=fast), expired["state"],
            now=1000 + 21600 + 1800
        )
        self.assertIsNone(again["alert"])
        self.assertFalse(again["state"]["active"])

    def test_expired_wave_requires_momentum_to_clear_before_rearming(self):
        fast = {"early_impulse": True, "windows": {"15m": 2.2},
                "corroboration": ["حجم"]}
        first = classify_wave_alert("CFGIRT", analysis(price=100, fast=fast), now=1000)
        expired = classify_wave_alert(
            "CFGIRT", analysis(price=112), first["state"], now=1000 + 21600
        )
        still_same_wave = classify_wave_alert(
            "CFGIRT", analysis(price=113, fast=fast), expired["state"],
            now=1000 + 21600 + 7200
        )
        self.assertIsNone(still_same_wave["alert"])
        self.assertFalse(still_same_wave["state"]["active"])
        cleared = classify_wave_alert(
            "CFGIRT", analysis(price=110), still_same_wave["state"],
            now=1000 + 21600 + 7300
        )
        self.assertFalse(cleared["state"]["awaiting_fresh_impulse"])
        fresh = classify_wave_alert(
            "CFGIRT", analysis(price=111, fast=fast), cleared["state"],
            now=1000 + 21600 + 7400
        )
        self.assertEqual(fresh["alert"]["type"], "wave_start")
        self.assertEqual(fresh["state"]["start_time"], 1000 + 21600 + 7400)

    def test_only_irt_symbols_are_allowed(self):
        with self.assertRaises(ValueError):
            classify_wave_alert("BTCUSDT", analysis(h1=2.6), now=1000)


    def test_initial_surge_watch_then_separate_confirmation(self):
        fast_watch = {
            "surge_watch": True, "surge_reference_price": 112.0,
            "early_impulse": False, "windows": {"5m": 0.0},
            "rvol5m_positive": 10.0,
        }
        first = classify_wave_alert(
            "BANKIRT", analysis(price=100.0, fast=fast_watch), now=1000
        )
        self.assertEqual(first["alert"]["type"], "wave_surge_watch")
        self.assertIn("112.00", first["alert"]["message"])

        fast_confirmed = {
            "surge_watch": False, "early_impulse": True,
            "volume_demand_confirmed": True,
            "windows": {"5m": 1.2, "15m": 2.6},
            "corroboration": ["افزایش پیوسته حجم"],
        }
        second = classify_wave_alert(
            "BANKIRT", analysis(price=106.0, fast=fast_confirmed),
            first["state"], now=1900,
        )
        self.assertEqual(second["alert"]["type"], "wave_confirmed")

if __name__ == "__main__":
    unittest.main()
