import unittest

from virtual_trader.swing_engine import analyze_swing_entry


def rising_data(step=0.003, volume_growth=True):
    h4 = []
    price = 100.0
    start = 1_700_000_000
    for i in range(31):
        opening = price
        price *= 1 + step
        h4.append({
            "time": start + i * 14400, "open": opening,
            "high": price * 1.004, "low": opening * 0.997,
            "close": price, "volume": 100 * (1.08 ** max(0, i - 21)) if volume_growth else 100,
            "is_closed": True,
        })
    daily = []
    for i in range(6):
        index = min(i * 5, len(h4) - 1)
        row = h4[index]
        daily.append({
            "time": 1_700_000_000 + i * 86400,
            "open": row["open"], "high": row["high"],
            "low": row["low"], "close": row["close"],
            "volume": row["volume"], "is_closed": True,
        })
    return h4, daily


class SwingEngineTests(unittest.TestCase):
    def test_independent_2_to_5_day_trend_can_generate_entry(self):
        h4, daily = rising_data()
        result = analyze_swing_entry(h4, daily, live_price=h4[-1]["close"])
        self.assertEqual(result["stage"], "swing_entry_candidate")
        self.assertFalse(result["entry_authorized"])
        self.assertEqual(result["engine"], "swing")
        self.assertGreater(result["metrics"]["return_72h_percent"], 2.5)

    def test_rejects_late_two_day_move_like_xdpirt(self):
        h4, daily = rising_data(step=0.024305848596)
        result = analyze_swing_entry(h4, daily, live_price=h4[-1]["close"])
        self.assertEqual(result["stage"], "late_move")
        self.assertAlmostEqual(result["metrics"]["return_48h_percent"], 33.4, places=1)
        self.assertIn("تعقیبی", " ".join(result["reasons"]))

    def test_volume_progression_is_required(self):
        h4, daily = rising_data(volume_growth=False)
        result = analyze_swing_entry(h4, daily, live_price=h4[-1]["close"])
        self.assertNotEqual(result["stage"], "swing_entry_candidate")
        self.assertTrue(any("حجم" in reason for reason in result["reasons"]))

    def test_missing_daily_history_fails_closed_for_swing_only(self):
        h4, _ = rising_data()
        result = analyze_swing_entry(h4, [], live_price=h4[-1]["close"])
        self.assertEqual(result["stage"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
