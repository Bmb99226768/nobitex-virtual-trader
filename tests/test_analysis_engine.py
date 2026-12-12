import unittest

from virtual_trader.intraday_engine import (
    normalize_ohlcv, aggregate_candles, calculate_features, analyze_price_wave,
    _ema, _ema_series,
)
from virtual_trader.trend_engine import classify_market_structure
from virtual_trader.wave import analyze_long_term_wave


def candles(count=120, interval=300, growth=0.001):
    rows=[]
    price=100.0
    for i in range(count):
        nxt=price*(1+growth)
        rows.append({"time":1800000000+i*interval,"open":price,"high":nxt*1.002,
                     "low":price*0.998,"close":nxt,"volume":100.0+(20 if i==count-1 else 0)})
        price=nxt
    return rows


class PortedAnalysisTests(unittest.TestCase):
    def test_normalize_sorts_deduplicates_and_rejects_bad_ohlc(self):
        rows=candles(4)
        bad=dict(rows[1], high=1)
        out=normalize_ohlcv([rows[2], rows[0], rows[1], bad, rows[2]])
        self.assertEqual(len(out),3)
        self.assertEqual([x["time"] for x in out],sorted(x["time"] for x in out))

    def test_aggregate_requires_complete_five_minute_bucket(self):
        rows=candles(6)
        self.assertEqual(len(aggregate_candles(rows[:2],900)),0)
        self.assertEqual(len(aggregate_candles(rows[:3],900)),1)
        self.assertEqual(len(aggregate_candles(rows[:6],900)),2)

    def test_ema_series_matches_prefix_calculation(self):
        values = [100.0 + index * 0.7 + (index % 5) for index in range(120)]
        for period in (12, 26):
            series = _ema_series(values, period)
            self.assertEqual(len(series), len(values))
            for end in range(period, len(values) + 1):
                self.assertAlmostEqual(series[end - 1], _ema(values[:end], period), places=10)

    def test_aggregate_discards_bucket_with_missing_five_minute_slot(self):
        rows = candles(6)
        result = aggregate_candles([rows[0], rows[2], rows[3], rows[4], rows[5]], 900)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["time"], rows[3]["time"] // 900 * 900)

    def test_features_are_computed_from_closed_contiguous_candles(self):
        result=calculate_features(candles(100),expected_interval_seconds=300)
        self.assertEqual(result["status"],"ok")
        self.assertIsNotNone(result["ema20"])
        self.assertIsNotNone(result["rsi14"])
        self.assertIsNotNone(result["atr14"])

    def test_market_structure_recognizes_clean_uptrend(self):
        result=classify_market_structure(candles(24,interval=3600,growth=0.003))
        self.assertEqual(result["status"],"uptrend")

    def test_short_wave_reports_intraday_returns(self):
        result=analyze_price_wave(candles(73))
        self.assertIn("1h",result["changes"])
        self.assertIn("6h",result["changes"])

    def test_long_wave_records_24_48_72_96_hour_start_and_return(self):
        rows=candles(97,interval=3600,growth=0.001)
        result=analyze_long_term_wave(rows)
        self.assertTrue(result["windows"]["24h"]["available"])
        self.assertTrue(result["windows"]["96h"]["available"])
        self.assertAlmostEqual(result["windows"]["24h"]["change_percent"],
                               ((rows[-1]["close"]/rows[-25]["close"])-1)*100,places=3)
        self.assertEqual(result["windows"]["96h"]["start_time"],int(rows[0]["time"]))

    def test_long_wave_does_not_bridge_missing_hour(self):
        rows=candles(97,interval=3600)
        rows.pop(50)
        result=analyze_long_term_wave(rows)
        self.assertFalse(result["windows"]["96h"]["available"])
        self.assertTrue(result["windows"]["24h"]["available"])

if __name__=="__main__":
    unittest.main()
