import unittest

from virtual_trader.intraday_engine import evaluate_early_setup


def frame(structure):
    return {
        "status": "ok",
        "market_structure": {"status": structure},
        "ema20": 105.0,
        "ema50": 100.0,
        "macd_hist": 1.0,
        "rsi14": 55.0,
        "rvol20": 1.4,
        "atr14": 2.0,
        "close": 108.0,
    }


class PullbackAwareSetupTests(unittest.TestCase):
    def test_controlled_correction_stays_under_observation(self):
        result = evaluate_early_setup(
            frame("downtrend"),
            frame("downtrend"),
            hourly=frame("uptrend"),
            four_hour=frame("uptrend"),
            price_wave={
                "correction_recovery": True,
                "triggers": [],
            },
        )
        self.assertEqual(result["stage"], "forming")
        self.assertFalse(result.get("entry_authorized", False))

    def test_recovery_can_confirm_only_after_five_minute_turn_and_15m_neutrality(self):
        result = evaluate_early_setup(
            frame("uptrend"),
            frame("mixed"),
            hourly=frame("uptrend"),
            four_hour=frame("uptrend"),
            price_wave={
                "correction_recovery": True,
                "triggers": [],
            },
        )
        self.assertEqual(result["stage"], "buy_confirmed")

    def test_15m_downtrend_never_becomes_buy_even_if_recovery_pattern_exists(self):
        result = evaluate_early_setup(
            frame("uptrend"),
            frame("downtrend"),
            hourly=frame("uptrend"),
            four_hour=frame("uptrend"),
            price_wave={
                "correction_recovery": True,
                "triggers": [],
            },
        )
        self.assertEqual(result["stage"], "forming")


if __name__ == "__main__":
    unittest.main()
