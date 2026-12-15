import unittest

from virtual_trader.fast_momentum import analyze_fast_momentum


def sample_candles(*, rising_volume=True, bullish=True):
    rows = []
    for i in range(13):
        volume = 100.0
        if rising_volume and i >= 10:
            volume = 150.0
        open_price = 100.0 * ((1.008 if bullish else 0.992) ** i)
        close = open_price * (1.008 if bullish else 0.992)
        rows.append({
            "time": 1_800_000_000 + i * 300,
            "open": open_price,
            "high": max(open_price, close) * 1.005,
            "low": min(open_price, close) * 0.995,
            "close": close,
            "volume": volume,
        })
    return rows


class FastMomentumVolumeTests(unittest.TestCase):
    def test_confirms_multi_candle_volume_expansion_with_positive_pressure(self):
        result = analyze_fast_momentum(sample_candles())
        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(result["volume_trend_ratio_3v3"], 1.10)
        self.assertGreaterEqual(result["buy_pressure_proxy"], 0.55)
        self.assertTrue(result["volume_demand_confirmed"])
        self.assertTrue(result["early_impulse"])

    def test_high_volume_with_bearish_candles_is_not_buy_confirmation(self):
        result = analyze_fast_momentum(sample_candles(bullish=False))
        self.assertGreaterEqual(result["volume_trend_ratio_3v3"], 1.10)
        self.assertFalse(result["volume_demand_confirmed"])
        self.assertFalse(result["early_impulse"])

    def test_flat_volume_is_not_buy_confirmation(self):
        result = analyze_fast_momentum(sample_candles(rising_volume=False))
        self.assertLess(result["volume_trend_ratio_3v3"], 1.10)
        self.assertFalse(result["volume_demand_confirmed"])

    def test_one_percent_short_fluctuation_without_continuation_is_not_early_wave(self):
        rows = sample_candles()
        # Replace the last candles with the CHZ-like pattern: only ~1.1% over
        # 10-15m, negative 30m/longer context and no sustained continuation.
        for index in range(len(rows)):
            rows[index]["open"] = 100.0
            rows[index]["close"] = 100.0
            rows[index]["high"] = 100.2
            rows[index]["low"] = 99.8
            rows[index]["volume"] = 100.0
        rows[-3]["close"] = 100.4
        rows[-3]["high"] = 100.5
        rows[-2]["open"] = 100.4
        rows[-2]["close"] = 100.7
        rows[-2]["high"] = 100.8
        rows[-1]["open"] = 100.7
        rows[-1]["close"] = 101.1
        rows[-1]["high"] = 101.2
        result = analyze_fast_momentum(rows)
        self.assertFalse(result["early_impulse"])


    def test_surge_watch_detects_high_volume_wick_without_buy_confirmation(self):
        rows = []
        for i in range(20):
            rows.append({
                "time": 1_800_000_000 + i * 300,
                "open": 100.0, "high": 100.1, "low": 99.9,
                "close": 100.0, "volume": 100.0,
            })
        rows[-1].update({"high": 112.0, "volume": 1000.0})
        result = analyze_fast_momentum(rows)
        self.assertTrue(result["surge_watch"])
        self.assertFalse(result["early_impulse"])
        self.assertFalse(result["volume_demand_confirmed"])
        self.assertEqual(result["surge_reference_price"], 112.0)

    def test_positive_volume_baseline_confirms_continuation_after_initial_spike(self):
        rows = []
        for i in range(25):
            rows.append({
                "time": 1_800_000_000 + i * 300,
                "open": 100.0, "high": 100.1, "low": 99.9,
                "close": 100.0, "volume": 100.0,
            })
        updates = {
            19: (100.0, 100.6, 99.9, 100.5, 500.0),
            20: (100.5, 100.6, 100.3, 100.4, 500.0),
            21: (100.4, 101.1, 100.3, 101.0, 500.0),
            22: (101.0, 103.1, 100.9, 103.0, 300.0),
            23: (103.0, 103.1, 102.8, 102.9, 300.0),
            24: (102.9, 106.1, 102.8, 106.0, 450.0),
        }
        for i, values in updates.items():
            rows[i].update(dict(zip(("open", "high", "low", "close", "volume"), values)))
        result = analyze_fast_momentum(rows)
        self.assertGreaterEqual(result["rvol5m_positive"], 1.8)
        self.assertLess(result["volume_trend_ratio_3v3"], 1.2)
        self.assertTrue(result["volume_demand_confirmed"])
        self.assertTrue(result["early_impulse"])

if __name__ == "__main__":
    unittest.main()
