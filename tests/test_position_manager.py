import unittest
from decimal import Decimal

from virtual_trader.paper_broker import PaperBroker
from virtual_trader.position_manager import (
    PositionManagerConfig, supervise_position, supervise_explosive_position,
)


def book():
    return {"bids": [[109, 10], [108, 20]], "asks": [[110, 10], [111, 20]]}


class PositionManagerTests(unittest.TestCase):
    def setUp(self):
        self.broker = PaperBroker()
        self.broker.submit_market_buy("BTCIRT", book(), budget_toman=1000,
                                      fee_rate=0, timestamp=1)
        self.config = PositionManagerConfig(
            initial_atr_multiple=2, support_buffer_atr=0.25,
            activation_atr=2, trail_atr_multiple=2,
            structure_buffer_atr=0.25,
        )

    def test_initial_stop_is_created_and_never_moves_down(self):
        result = supervise_position(
            self.broker, "BTCIRT", current_price=115, atr=2,
            support_price=105, confirmed_swing_low=106,
            order_book=book(), fee_rate=0, timestamp=2, config=self.config)
        self.assertEqual(result["status"], "holding")
        old_stop = Decimal(result["stop_price"])
        result2 = supervise_position(
            self.broker, "BTCIRT", current_price=116, atr=2,
            support_price=105, confirmed_swing_low=107,
            order_book=book(), fee_rate=0, timestamp=3, config=self.config)
        self.assertGreaterEqual(Decimal(result2["stop_price"]), old_stop)

    def test_stop_moves_to_net_break_even_after_one_r_and_never_down(self):
        position = self.broker.positions["BTCIRT"]
        position.stop_price = Decimal("90")
        position.initial_stop_price = Decimal("90")
        first = supervise_position(
            self.broker, "BTCIRT", current_price=132, atr=20,
            support_price=80, confirmed_swing_low=90,
            order_book=book(), fee_rate=0, timestamp=20, config=self.config,
        )
        self.assertEqual(first["status"], "holding")
        self.assertGreater(Decimal(first["stop_price"]), position.average_entry_price)
        self.assertGreaterEqual(
            Decimal(first["stop_price"]),
            Decimal("110.11"),
        )
        restored = PaperBroker.restore(self.broker.snapshot())
        self.assertEqual(
            restored.positions["BTCIRT"].initial_stop_price,
            Decimal("90"),
        )
        second = supervise_position(
            self.broker, "BTCIRT", current_price=109, atr=20,
            support_price=80, confirmed_swing_low=90,
            order_book=book(), fee_rate=0, timestamp=21, config=self.config,
        )
        self.assertEqual(second["status"], "exit_submitted")
        self.assertNotIn("BTCIRT", self.broker.positions)

    def test_stop_trigger_uses_current_bid_book_for_exit(self):
        result = supervise_position(
            self.broker, "BTCIRT", current_price=80, atr=2,
            support_price=105, confirmed_swing_low=106,
            order_book=book(), fee_rate=0, timestamp=4, config=self.config)
        self.assertEqual(result["status"], "exit_submitted")
        self.assertEqual(result["exit_order"]["side"], "sell")
        self.assertNotIn("BTCIRT", self.broker.positions)

    def test_unknown_position_does_not_create_order(self):
        result = supervise_position(
            self.broker, "ETHIRT", current_price=100, atr=2,
            support_price=95, confirmed_swing_low=96,
            order_book=book(), fee_rate=0, timestamp=4, config=self.config)
        self.assertEqual(result["status"], "no_position")

    def test_explosive_engine_executes_partial_exit_and_persists_flag(self):
        position = self.broker.positions["BTCIRT"]
        position.high_watermark = Decimal("145")
        result = supervise_explosive_position(
            self.broker, "BTCIRT", current_price=145, order_book=book(),
            fee_rate=0, timestamp=5, return_5m_percent=1.0,
            orderbook_imbalance=1.4,
        )
        self.assertEqual(result["status"], "exit_filled")
        self.assertEqual(result["decision"]["action"], "partial_exit")
        self.assertIn("BTCIRT", self.broker.positions)
        self.assertTrue(self.broker.positions["BTCIRT"].explosive_partial_taken)
        restored = PaperBroker.restore(self.broker.snapshot())
        self.assertTrue(restored.positions["BTCIRT"].explosive_partial_taken)

    def test_explosive_profit_protection_locks_fee_aware_net_gain(self):
        position = self.broker.positions["BTCIRT"]
        position.high_watermark = Decimal("114.5")
        deep_book = {
            "bids": [[114, 100], [113, 100]],
            "asks": [[115, 100], [116, 100]],
        }
        result = supervise_explosive_position(
            self.broker, "BTCIRT", current_price=114.5, order_book=deep_book,
            fee_rate=0.0025, timestamp=9, return_5m_percent=0.2,
            orderbook_imbalance=1.3, protective_atr=0.5,
            minimum_locked_profit_percent=2.0, exit_slippage_rate=0.001,
        )
        self.assertEqual(result["status"], "profit_protected")
        stop = Decimal(result["stop_price"])
        self.assertGreater(stop, position.average_entry_price)
        net_after_costs = (
            stop * Decimal("0.999") * Decimal("0.9975")
            / position.average_entry_price - 1
        ) * 100
        self.assertGreaterEqual(net_after_costs, Decimal("2.0"))

    def test_explosive_engine_executes_full_exit_after_peak_giveback(self):
        position = self.broker.positions["BTCIRT"]
        position.high_watermark = Decimal("155")
        deep_book = {
            "bids": [[134, 100], [133, 100]],
            "asks": [[135, 100], [136, 100]],
        }
        result = supervise_explosive_position(
            self.broker, "BTCIRT", current_price=135, order_book=deep_book,
            fee_rate=0, timestamp=6, return_5m_percent=-1.0,
            orderbook_imbalance=1.0,
        )
        self.assertEqual(result["decision"]["action"], "exit_all")
        self.assertEqual(result["status"], "exit_filled")
        self.assertNotIn("BTCIRT", self.broker.positions)

    def test_stop_trigger_remains_latched_after_partial_fill_and_price_bounce(self):
        position = self.broker.positions["BTCIRT"]
        position.stop_price = Decimal("100")
        shallow = {
            "bids": [[99, 1]],
            "asks": [[101, 100]],
        }
        first = supervise_position(
            self.broker, "BTCIRT", current_price=95, atr=2,
            support_price=105, confirmed_swing_low=106,
            order_book=shallow, fee_rate=0, timestamp=7, config=self.config,
        )
        self.assertTrue(self.broker.positions["BTCIRT"].stop_exit_triggered)
        self.assertEqual(first["exit_order"]["status"], "partially_filled")
        deep = {
            "bids": [[120, 100], [119, 100]],
            "asks": [[121, 100], [122, 100]],
        }
        second = supervise_position(
            self.broker, "BTCIRT", current_price=120, atr=2,
            support_price=105, confirmed_swing_low=106,
            order_book=deep, fee_rate=0, timestamp=8, config=self.config,
        )
        self.assertEqual(second["status"], "exit_submitted")
        self.assertNotIn("BTCIRT", self.broker.positions)


if __name__ == "__main__":
    unittest.main()
