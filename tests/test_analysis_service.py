import unittest
from dataclasses import dataclass

from virtual_trader.analysis_service import analyze_market_snapshot
from virtual_trader.intraday_engine import evaluate_early_setup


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


@dataclass
class MarketCandle:
    timestamp: int
    open_toman: float
    high_toman: float
    low_toman: float
    close_toman: float
    volume: float
    is_closed: bool = True


class AnalysisServiceTests(unittest.TestCase):
    def test_accepts_typed_nobitex_candles_and_drops_open_candle(self):
        rows = make_candles(250, 300)
        typed = [MarketCandle(
            int(x["time"]), x["open"], x["high"], x["low"],
            x["close"], x["volume"], True
        ) for x in rows]
        typed[-1].is_closed = False
        result = analyze_market_snapshot(
            candles_5m=typed,
            candles_1h=make_candles(120,3600),
            candles_4h=make_candles(80,14400),
        )
        self.assertEqual(result["status"], "ok")
        self.assertLess(result["timeframes"]["5m"]["candle_time"], rows[-1]["time"])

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

    def test_watch_explosive_state_survives_missing_daily_change(self):
        flat = make_candles(250, 300, growth=0.0)
        for row in flat:
            row.update({
                "open": 50000.0, "high": 50050.0, "low": 49950.0,
                "close": 50000.0, "volume": 100.0,
            })
        result = analyze_market_snapshot(
            candles_5m=flat,
            candles_1h=make_candles(120, 3600),
            candles_4h=make_candles(80, 14400),
            live_price=50000.0,
            symbol="TESTIRT",
            day_change_percent=None,
        )
        self.assertEqual(result["explosive_momentum"]["stage"], "watch")
        self.assertEqual(result["explosive_opportunity"]["stage"], "watch")
        self.assertFalse(result["explosive_opportunity"]["entry_authorized"])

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

    def test_short_impulse_waits_for_bullish_five_minute_structure_despite_high_daily_change(self):
        five = make_candles(250, 300, growth=0.0001)
        for row in five:
            for field in ("open", "high", "low", "close"):
                row[field] *= 100
        for index in range(len(five) - 3, len(five)):
            previous = five[index - 1]["close"]
            close = previous * 1.01
            five[index].update({
                "open": previous, "close": close,
                "high": close * 1.002, "low": previous * 0.998,
                "volume": 300.0,
            })
        result = analyze_market_snapshot(
            candles_5m=five,
            candles_1h=make_candles(120, 3600),
            candles_4h=make_candles(80, 14400),
            live_price=five[-1]["close"],
            day_change_percent=48,
            symbol="PONSIRT",
            order_book={
                "bids": [[five[-1]["close"] * 0.999, 300],
                         [five[-1]["close"] * 0.998, 200]],
                "asks": [[five[-1]["close"] * 1.001, 100],
                         [five[-1]["close"] * 1.002, 100]],
                "spread_percent": 0.2,
            },
        )
        self.assertEqual(result["explosive_momentum"]["stage"], "explosive_candidate")
        self.assertEqual(result["explosive_opportunity"]["stage"], "watch")
        self.assertFalse(result["explosive_opportunity"]["entry_authorized"])
        self.assertIn("۵دقیقه", result["explosive_opportunity"]["reasons"][0])


    def test_forming_hourly_candle_can_confirm_provisional_bullish_context(self):
        five = {
            "status": "ok", "market_structure": {"status": "uptrend"},
            "ema20": 105.0, "ema50": 100.0, "macd_hist": 1.0,
            "rsi14": 74.0, "rvol20": 2.0, "atr14": 1.0, "close": 109.0,
        }
        fifteen = {"status": "ok", "market_structure": {"status": "uptrend"}}
        hourly = {
            "status": "ok", "market_structure": {"status": "range"},
            "recent_candles": [{"time": 3600, "open": 100.0, "close": 101.0}],
        }
        four_hour = {"status": "ok", "market_structure": {"status": "range"}}
        result = evaluate_early_setup(
            five, fifteen, hourly=hourly, four_hour=four_hour,
            live_price=106.0,
            live_hourly={"time": 7200, "open": 101.0},
            price_wave={"triggers": [], "fast_momentum": {
                "early_impulse": True, "volume_demand_confirmed": True,
                "corroboration": ["افزایش حجم"],
            }},
        )
        self.assertEqual(result["stage"], "momentum_alert")
        self.assertTrue(result["entry_context"]["hourly_live_bullish"])
        self.assertTrue(result["entry_context"]["four_hour_not_downtrend"])

if __name__=="__main__":
    unittest.main()
