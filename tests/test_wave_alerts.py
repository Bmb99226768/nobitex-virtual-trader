import unittest

from virtual_trader.wave_alerts import classify_wave_alert


def analysis(*, h1=0.0, h2=0.0, h3=0.0, d1=0.0, d2=0.0,
             price=100.0, stage="forming"):
    return {
        "short_wave": {"changes": {"1h": h1, "2h": h2, "3h": h3}},
        "long_wave": {"windows": {
            "24h": {"available": True, "change_percent": d1},
            "48h": {"available": True, "change_percent": d2},
        }},
        "timeframes": {"5m": {"close": price}},
        "setup": {"stage": stage},
    }


class WaveAlertTests(unittest.TestCase):
    def test_first_wave_alert_is_early_and_not_buy_confirmation(self):
        result = classify_wave_alert("PONSIRT", analysis(h1=1.2), now=1000)
        self.assertEqual(result["alert"]["type"], "wave_start")
        self.assertIn("تأیید خرید نیست", result["alert"]["message"])
        self.assertEqual(result["state"]["start_price"], 100.0)

    def test_repeated_start_is_suppressed(self):
        first = classify_wave_alert("PONSIRT", analysis(h1=1.2), now=1000)
        second = classify_wave_alert("PONSIRT", analysis(h1=1.3),
                                     first["state"], now=1100)
        self.assertIsNone(second["alert"])
        self.assertEqual(second["state"]["start_time"], 1000)

    def test_correction_keeps_wave_reference_until_invalidation(self):
        first = classify_wave_alert("PONSIRT", analysis(h1=1.2), now=1000)
        correction = classify_wave_alert("PONSIRT", analysis(h1=-1.0, price=98),
                                         first["state"], now=2000)
        self.assertTrue(correction["state"]["active"])
        self.assertEqual(correction["state"]["start_price"], 100.0)
        invalid = classify_wave_alert("PONSIRT", analysis(h1=-2, price=96),
                                      correction["state"], now=3000)
        self.assertEqual(invalid["alert"]["type"], "wave_invalidated")

    def test_strengthening_has_cooldown_and_separate_entry_event(self):
        first = classify_wave_alert("PONSIRT", analysis(h1=1.2), now=1000)
        stronger = classify_wave_alert(
            "PONSIRT", analysis(h1=2.0, h2=2.1, h3=2.6, d1=3.0, d2=4.0),
            first["state"], now=14000,
        )
        self.assertEqual(stronger["alert"]["type"], "wave_strengthening")
        entry = classify_wave_alert(
            "PONSIRT", analysis(h1=2.0, h2=2.1, h3=2.6, d1=3.0, d2=4.0,
                                stage="buy_confirmed"),
            stronger["state"], now=15000,
        )
        self.assertEqual(entry["alert"]["type"], "entry_candidate")

    def test_only_irt_symbols_are_allowed(self):
        with self.assertRaises(ValueError):
            classify_wave_alert("BTCUSDT", analysis(h1=2), now=1000)


if __name__ == "__main__":
    unittest.main()
