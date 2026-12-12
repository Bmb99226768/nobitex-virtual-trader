import unittest

from virtual_trader.fast_momentum import analyze_fast_momentum


def sample_candles(*, rising_volume=True, bullish=True):
    rows = []
    for i in range(13):
        volume = 100.0
        if rising_volume and i >= 10:
            volume = 150.0
        if bullish:
            open_price, close = 100.0, 101.0
        else:
            open_price, close = 101.0, 100.0
        rows.append({
            "time": 1_800_000_000 + i * 300,
            "open": open_price,
            "high": 102.0,
            "low": 99.0,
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

    def test_high_volume_with_bearish_candles_is_not_buy_confirmation(self):
        result = analyze_fast_momentum(sample_candles(bullish=False))
        self.assertGreaterEqual(result["volume_trend_ratio_3v3"], 1.10)
        self.assertFalse(result["volume_demand_confirmed"])

    def test_flat_volume_is_not_buy_confirmation(self):
        result = analyze_fast_momentum(sample_candles(rising_volume=False))
        self.assertLess(result["volume_trend_ratio_3v3"], 1.10)
        self.assertFalse(result["volume_demand_confirmed"])


if __name__ == "__main__":
    unittest.main()
