import unittest
from virtual_trader.strategy import score_opportunity, score_explosive_opportunity


def frame(structure="uptrend"):
    return {"status": "ok", "market_structure": {"status": structure},
            "rsi14": 58, "macd_hist": 1.2, "rvol20": 1.5,
            "ema20": 110, "ema50": 105}


def snapshot(stage="buy_confirmed", structure="uptrend"):
    return {"status": "ok", "timeframes": {
        "5m": frame(structure), "15m": frame(structure),
        "1h": frame(structure), "4h": frame(structure)},
        "setup": {"stage": stage},
        "short_wave": {"fast_momentum": {
            "volume_demand_confirmed": True,
            "volume_trend_ratio_3v3": 1.25,
            "buy_pressure_proxy": 0.62,
        }}}


class StrategyTests(unittest.TestCase):
    def test_strong_confirmed_setup_is_candidate_not_order(self):
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=3,
            analysis=snapshot(), order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "entry_candidate")
        self.assertFalse(result["entry_authorized"])


    def test_short_timeframe_correction_is_watch_not_hard_rejection(self):
        analysis = snapshot()
        analysis["timeframes"]["15m"] = frame("downtrend")
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=3,
            analysis=analysis, order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "watch")
        self.assertNotIn("blocks", result)
        self.assertFalse(result["entry_authorized"])

    def test_mixed_15m_structure_can_confirm_when_other_gates_pass(self):
        analysis = snapshot()
        analysis["timeframes"]["15m"] = frame("mixed")
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=3,
            analysis=analysis, order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "entry_candidate")
        self.assertFalse(result["entry_authorized"])

    def test_higher_timeframe_downtrend_remains_a_hard_block(self):
        analysis = snapshot()
        analysis["timeframes"]["1h"] = frame("downtrend")
        result = score_opportunity(
            symbol="BTCIRT", price_toman=50000, day_change_percent=3,
            analysis=analysis, order_book={"spread_percent": 0.3})
        self.assertEqual(result["stage"], "rejected")
        self.assertTrue(any("۱ساعت" in item for item in result["blocks"]))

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

    def test_fresh_explosive_setup_can_bypass_ordinary_daily_chase_gate(self):
        result = score_explosive_opportunity(
            symbol="PONSIRT", price_toman=25000, day_change_percent=48,
            explosive_assessment={"stage": "explosive_candidate", "score": 4},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "explosive_entry_candidate")
        self.assertFalse(result["entry_authorized"])

    def test_late_explosive_move_is_rejected_even_with_daily_change(self):
        result = score_explosive_opportunity(
            symbol="PONSIRT", price_toman=25000, day_change_percent=48,
            explosive_assessment={"stage": "late_move", "score": 5},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "rejected")

    def test_explosive_strategy_keeps_price_and_spread_hard_limits(self):
        result = score_explosive_opportunity(
            symbol="PONSIRT", price_toman=800, day_change_percent=5,
            explosive_assessment={"stage": "explosive_candidate"},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "rejected")
        result = score_explosive_opportunity(
            symbol="PONSIRT", price_toman=25000, day_change_percent=5,
            explosive_assessment={"stage": "explosive_candidate"},
            order_book={"spread_percent": 2.0},
        )
        self.assertEqual(result["stage"], "rejected")


if __name__ == "__main__":
    unittest.main()
