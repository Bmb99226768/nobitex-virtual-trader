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
            explosive_assessment={"stage": "explosive_candidate", "score": 4, "breakout": True, "live_short_impulse": True,
                                  "returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}, "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "explosive_entry_candidate")
        self.assertTrue(result["entry_authorized"])

    def test_blocks_explosive_entry_when_10m_or_15m_momentum_is_negative(self):
        result = score_explosive_opportunity(
            symbol="EIGENIRT", price_toman=25145, day_change_percent=12,
            explosive_assessment={"stage": "explosive_candidate", "score": 4, "breakout": True, "live_short_impulse": True,
                                  "returns": {"5m": 0.1, "10m": -0.413, "15m": -0.413}, "live_returns": {"5m": 0.1, "10m": -0.413, "15m": -0.413}},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "watch")
        self.assertFalse(result["entry_authorized"])
        self.assertIn("short_window_returns", result)

    def test_blocks_explosive_entry_when_short_window_returns_are_missing(self):
        result = score_explosive_opportunity(
            symbol="EIGENIRT", price_toman=25145, day_change_percent=12,
            explosive_assessment={"stage": "explosive_candidate", "score": 4},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "watch")
        self.assertFalse(result["entry_authorized"])

    def test_quiet_and_insufficient_explosive_states_are_preserved(self):
        for stage in ("quiet", "insufficient_data"):
            result = score_explosive_opportunity(
                symbol="BTCIRT", price_toman=50000, day_change_percent=0,
                explosive_assessment={"stage": stage, "reasons": ["test"]},
                order_book={"spread_percent": 0.3},
            )
            self.assertEqual(result["stage"], stage)
            self.assertFalse(result["entry_authorized"])

    def test_quiet_and_insufficient_states_survive_missing_daily_change(self):
        for stage in ("quiet", "insufficient_data"):
            result = score_explosive_opportunity(
                symbol="BTCIRT", price_toman=50000, day_change_percent=None,
                explosive_assessment={"stage": stage, "reasons": ["test"]},
                order_book={"spread_percent": 0.3},
            )
            self.assertEqual(result["stage"], stage)
            self.assertFalse(result["entry_authorized"])

    def test_fresh_explosive_candidate_does_not_require_daily_change(self):
        result = score_explosive_opportunity(
            symbol="ATIRT", price_toman=25000, day_change_percent=None,
            explosive_assessment={"stage": "explosive_candidate", "score": 4, "breakout": True, "live_short_impulse": True,
                                  "returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}, "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}},
            order_book={"spread_percent": 0.6},
        )
        self.assertEqual(result["stage"], "explosive_entry_candidate")
        self.assertIsNone(result["day_change_percent"])
        self.assertTrue(result["entry_authorized"])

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
            explosive_assessment={"stage": "explosive_candidate", "breakout": True,
                                  "live_short_impulse": True,
                                  "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}},
            order_book={"spread_percent": 2.0},
        )
        self.assertEqual(result["stage"], "rejected")


    def test_live_five_minute_reversal_blocks_entry_even_if_closed_returns_are_positive(self):
        result = score_explosive_opportunity(
            symbol="GPSIRT", price_toman=2218.6, day_change_percent=12,
            explosive_assessment={
                "stage": "explosive_candidate", "score": 5, "breakout": True, "live_short_impulse": True,
                "returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}, "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
                "live_returns": {"5m": -0.35, "10m": 0.4, "15m": 1.1},
            },
            order_book={"spread_percent": 0.4},
        )
        self.assertEqual(result["stage"], "watch")
        self.assertFalse(result["entry_authorized"])
        self.assertEqual(result["short_window_returns"]["5m"], -0.35)

    def test_missing_live_five_minute_impulse_blocks_entry(self):
        result = score_explosive_opportunity(
            symbol="GPSIRT", price_toman=2218.6, day_change_percent=12,
            explosive_assessment={
                "stage": "explosive_candidate", "breakout": True, "live_short_impulse": True,
                "returns": {"10m": 0.4, "15m": 1.1}, "live_returns": {"10m": 0.4, "15m": 1.1},
            },
            order_book={"spread_percent": 0.4},
        )
        self.assertEqual(result["stage"], "watch")
        self.assertFalse(result["entry_authorized"])


    def test_five_minute_downtrend_still_blocks_scalp_entry(self):
        assessment = {
            "stage": "explosive_candidate", "score": 5, "breakout": True, "live_short_impulse": True,
            "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
        }
        result = score_explosive_opportunity(
            symbol="TESTIRT", price_toman=50000, day_change_percent=2,
            explosive_assessment=assessment,
            order_book={"spread_percent": 0.4},
            timeframe_structures={"5m": "downtrend", "15m": "uptrend", "1h": "uptrend", "4h": "uptrend"},
        )
        self.assertEqual(result["stage"], "watch")
        self.assertFalse(result["entry_authorized"])

    def test_explosive_entry_can_trigger_in_five_minute_range_after_live_breakout(self):
        assessment = {
            "stage": "explosive_candidate", "score": 5, "breakout": True, "live_short_impulse": True,
            "returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}, "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
            "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
        }
        result = score_explosive_opportunity(
            symbol="MMTIRT", price_toman=42400, day_change_percent=2,
            explosive_assessment=assessment,
            order_book={"spread_percent": 0.4},
            timeframe_structures={"5m": "range", "15m": "range", "1h": "uptrend", "4h": "range"},
        )
        self.assertEqual(result["stage"], "explosive_entry_candidate")
        self.assertTrue(result["entry_authorized"])

    def test_explosive_entry_rejects_countertrend_higher_timeframe(self):
        assessment = {
            "stage": "explosive_candidate", "score": 5, "breakout": True, "live_short_impulse": True,
            "returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}, "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
            "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
        }
        result = score_explosive_opportunity(
            symbol="TESTIRT", price_toman=50000, day_change_percent=2,
            explosive_assessment=assessment,
            order_book={"spread_percent": 0.4},
            timeframe_structures={"5m": "uptrend", "15m": "downtrend", "1h": "uptrend", "4h": "range"},
        )
        self.assertEqual(result["stage"], "explosive_entry_candidate")
        self.assertTrue(result["entry_authorized"])
        self.assertEqual(result["timeframe_structures"]["15m"], "downtrend")


    def test_explosive_entry_is_allowed_when_microstructure_is_confirmed(self):
        assessment = {
            "stage": "explosive_candidate", "score": 5, "breakout": True, "live_short_impulse": True,
            "returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8}, "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
            "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 1.8},
        }
        result = score_explosive_opportunity(
            symbol="TESTIRT", price_toman=50000, day_change_percent=2,
            explosive_assessment=assessment,
            order_book={"spread_percent": 0.4},
            timeframe_structures={"5m": "uptrend", "15m": "range", "1h": "uptrend", "4h": "range"},
        )
        self.assertEqual(result["stage"], "explosive_entry_candidate")
        self.assertTrue(result["entry_authorized"])

if __name__ == "__main__":
    unittest.main()
