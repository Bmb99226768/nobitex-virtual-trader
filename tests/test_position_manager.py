import unittest
from decimal import Decimal

from virtual_trader.paper_broker import PaperBroker
from virtual_trader.position_manager import PositionManagerConfig, supervise_position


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
            self.broker, "BTCIRT", current_price=111, atr=2,
            support_price=105, confirmed_swing_low=106,
            order_book=book(), fee_rate=0, timestamp=2, config=self.config)
        self.assertEqual(result["status"], "holding")
        old_stop = Decimal(result["stop_price"])
        result2 = supervise_position(
            self.broker, "BTCIRT", current_price=112, atr=2,
            support_price=105, confirmed_swing_low=107,
            order_book=book(), fee_rate=0, timestamp=3, config=self.config)
        self.assertGreaterEqual(Decimal(result2["stop_price"]), old_stop)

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


if __name__ == "__main__":
    unittest.main()
