import unittest

from virtual_trader.analysis_service import analyze_market_snapshot


def make_candles(count, interval, growth=0.001):
    result=[]
    price=100.0
    for i in range(count):
        nxt=price*(1+growth)
        result.append({"time":1800000000+i*interval,"open":price,
                       "high":nxt*1.002,"low":price*0.998,
                       "close":nxt,"volume":100.0+(30 if i==count-1 else 0)})
        price=nxt
    return result


class AnalysisServiceTests(unittest.TestCase):
    def test_snapshot_runs_all_timeframes_and_never_authorizes_order(self):
        result=analyze_market_snapshot(
            candles_5m=make_candles(250,300),
            candles_1h=make_candles(120,3600),
            candles_4h=make_candles(80,14400),
            live_price=make_candles(120,3600)[-1]["close"],
        )
        self.assertEqual(result["status"],"ok")
        self.assertEqual(set(result["timeframes"]),{"5m","15m","1h","4h"})
        self.assertIn("24h",result["long_wave"]["windows"])
        self.assertFalse(result["order_authorized"])

    def test_incomplete_15m_data_is_not_silently_filled(self):
        five=make_candles(250,300)
        five.pop(80)
        result=analyze_market_snapshot(
            candles_5m=five,
            candles_1h=make_candles(120,3600),
            candles_4h=make_candles(80,14400),
        )
        self.assertEqual(result["status"],"insufficient_data")
        self.assertFalse(result["order_authorized"])


if __name__=="__main__":
    unittest.main()
