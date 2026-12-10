import unittest
from virtual_trader.strategy import score_opportunity


def frame(structure="uptrend"):
    return {"status": "ok", "market_structure": {"status": structure},
            "rsi14": 58, "macd_hist": 1.2, "rvol20": 1.5,
            "ema20": 110, "ema50": 105}


def snapshot(stage="buy_confirmed", structure="uptrend"):
    return {"status": "ok", "timeframes": {
        "5m": frame(structure), "15m": frame(structure),
        "1h": frame(structure), "4h": frame(structure)},
        "setup": {"stage": stage}}


class StrategyTests(unittest.TestCase):
    def test_strong_confirmed_setup_is_candidate_not_order(self):
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=3,
            analysis=snapshot(), order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "entry_candidate")
        self.assertFalse(result["entry_authorized"])

    def test_early_wave_without_buy_confirmation_stays_watch(self):
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=3,
            analysis=snapshot("forming"), order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "watch")
        self.assertFalse(result["entry_authorized"])

    def test_rejects_price_and_spread_hard_limits(self):
        result = score_opportunity(
            symbol="BTCIRT", price_toman=500, day_change_percent=1,
            analysis=snapshot(), order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "rejected")
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=1,
            analysis=snapshot(), order_book={"spread_percent": 2.1})
        self.assertEqual(result["stage"], "rejected")

    def test_rejects_late_daily_chase(self):
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=11,
            analysis=snapshot(), order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "rejected")


if __name__ == "__main__":
    unittest.main()
