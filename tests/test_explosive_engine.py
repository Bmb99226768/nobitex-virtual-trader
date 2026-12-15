import unittest
from decimal import Decimal
from types import SimpleNamespace

from virtual_trader.explosive_engine import (
    assess_explosive_entry, evaluate_explosive_exit,
)


def candles(count=80, *, impulse=True, volume_spike=True):
    rows = []
    price = 100.0
    for i in range(count):
        change = 0.001
        if impulse and i >= count - 3:
            change = 0.009
        open_price = price
        price *= 1 + change
        rows.append({
            "time": (i + 1) * 300, "open": open_price,
            "high": price * 1.002, "low": open_price * 0.998,
            "close": price,
            "volume": 220 if volume_spike and i == count - 1 else 100,
        })
    return rows


def book(*, imbalance=1.5, spread=0.4):
    return {
        "bids": [[100, 150 * imbalance], [99, 100 * imbalance]],
        "asks": [[100 + spread, 100], [101 + spread, 100]],
        "spread_percent": spread,
    }


class ExplosiveEntryTests(unittest.TestCase):
    def test_detects_early_price_volume_breakout_and_demand(self):
        result = assess_explosive_entry(candles(), book())
        self.assertEqual(result["stage"], "explosive_candidate")
        self.assertIn("افزایش غیرعادی حجم کندل اخیر", result["confirmations"])
        self.assertIn("افزایش پیوسته حجم همراه با فشار خرید مثبت", result["confirmations"])
        self.assertTrue(result["volume_demand_confirmed"])
        self.assertFalse(result["entry_authorized"])

    def test_does_not_chase_already_parabolic_two_hour_move(self):
        rows = candles(80)
        # Manufacture an already-extended 2h run, while retaining fresh impulse.
        price = 100
        for i in range(80):
            price *= 1.012
            rows[i]["close"] = price
            rows[i]["open"] = price / 1.012
            rows[i]["high"] = price * 1.002
            rows[i]["low"] = price / 1.004 * 0.998
        result = assess_explosive_entry(rows, book())
        self.assertEqual(result["stage"], "late_move")

    def test_measures_four_to_six_hour_returns(self):
        rows = candles(80, impulse=False, volume_spike=False)
        price = 100.0
        for index, row in enumerate(rows):
            open_price = price
            price *= 1.003
            row.update({
                "open": open_price, "close": price,
                "high": price * 1.002, "low": open_price * 0.998,
            })
        result = assess_explosive_entry(rows, book())
        self.assertGreater(result["returns"]["240m"], 8.0)
        self.assertGreater(result["returns"]["300m"], 12.0)
        self.assertGreater(result["returns"]["360m"], 16.0)

    def test_rejects_wide_spread_even_with_impulse(self):
        result = assess_explosive_entry(candles(), book(spread=2.5))
        self.assertEqual(result["stage"], "watch")

    def test_flat_market_is_quiet_not_watch(self):
        rows = candles(80, impulse=False, volume_spike=False)
        # Replace the rising baseline with a flat, low-volume market.
        for i, row in enumerate(rows):
            row.update({
                "open": 100.0, "high": 100.1, "low": 99.9,
                "close": 100.0, "volume": 100.0,
            })
        result = assess_explosive_entry(rows, book(imbalance=1.0))
        self.assertEqual(result["stage"], "quiet")
        self.assertFalse(result["entry_authorized"])

    def test_insufficient_data_is_not_watch(self):
        result = assess_explosive_entry(candles(30), book())
        self.assertEqual(result["stage"], "insufficient_data")

    def test_requires_contiguous_candles(self):
        rows = candles()
        rows[-2]["time"] -= 60
        result = assess_explosive_entry(rows, book())
        self.assertEqual(result["stage"], "insufficient_data")

    def test_accepts_normalized_nobitex_orderbook_dataclasses(self):
        level = lambda price, quantity: SimpleNamespace(
            price_toman=Decimal(str(price)), quantity=Decimal(str(quantity))
        )
        normalized_book = SimpleNamespace(
            bids=(level(100, 150), level(99, 100)),
            asks=(level(101, 100), level(102, 100)),
            spread_percent=Decimal("0.995"),
        )
        result = assess_explosive_entry(candles(), normalized_book)
        self.assertEqual(result["stage"], "explosive_candidate")
        self.assertGreater(result["orderbook_imbalance"], 1.0)


class ExplosiveExitTests(unittest.TestCase):
    def test_holds_strong_move_without_small_fixed_target(self):
        result = evaluate_explosive_exit(
            entry_price=100, current_price=145, peak_price=148,
            return_5m_percent=0.8, orderbook_imbalance=1.4,
        )
        self.assertEqual(result["action"], "partial_exit")
        self.assertEqual(result["fraction"], 0.5)

    def test_protects_profit_on_two_reversal_signals(self):
        result = evaluate_explosive_exit(
            entry_price=100, current_price=128, peak_price=135,
            return_5m_percent=-2.5, orderbook_imbalance=0.6,
            below_micro_support=True,
        )
        self.assertEqual(result["action"], "exit_all")

    def test_exits_after_large_peak_giveback(self):
        result = evaluate_explosive_exit(
            entry_price=100, current_price=135, peak_price=155,
            return_5m_percent=-1, orderbook_imbalance=1.0,
        )
        self.assertEqual(result["action"], "exit_all")

    def test_keeps_position_when_no_reversal(self):
        result = evaluate_explosive_exit(
            entry_price=100, current_price=120, peak_price=122,
            return_5m_percent=0.4, orderbook_imbalance=1.5,
            partial_taken=True,
        )
        self.assertEqual(result["action"], "protect_profit")


    def test_first_profit_target_is_half_exit_at_five_point_five_percent(self):
        result = evaluate_explosive_exit(
            entry_price=100, current_price=105.5, peak_price=105.5,
            return_5m_percent=0.4, orderbook_imbalance=1.3,
        )
        self.assertEqual(result["action"], "partial_exit")
        self.assertEqual(result["fraction"], 0.5)
        self.assertIn("هدف اولیه سود", result["reason"])

if __name__ == "__main__":
    unittest.main()
