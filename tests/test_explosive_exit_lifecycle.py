import unittest
from decimal import Decimal

from virtual_trader.paper_broker import PaperBroker
from virtual_trader.position_manager import (
    PositionManagerConfig,
    supervise_explosive_position,
    supervise_position,
)


class ExplosiveExitLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.broker = PaperBroker()
        entry_book = {
            "bids": [[109, 100], [108, 100]],
            "asks": [[110, 100], [111, 100]],
        }
        self.broker.submit_market_buy(
            "WAVEIRT", entry_book, budget_toman=1000,
            fee_rate=0, timestamp=1,
        )
        self.position_config = PositionManagerConfig(
            initial_atr_multiple=2,
            support_buffer_atr=0.25,
            activation_atr=2,
            trail_atr_multiple=2,
            structure_buffer_atr=0.25,
        )
        self.deep_book = {
            "bids": [[114, 100], [113, 100]],
            "asks": [[115, 100], [116, 100]],
        }

    def test_partial_profit_then_monotonic_net_profit_stop_then_exit(self):
        position = self.broker.positions["WAVEIRT"]
        position.high_watermark = Decimal("115")

        partial = supervise_explosive_position(
            self.broker, "WAVEIRT", current_price=115,
            order_book=self.deep_book, fee_rate=0, timestamp=2,
            return_5m_percent=0.4, orderbook_imbalance=1.3,
        )
        self.assertEqual(partial["decision"]["action"], "partial_exit")
        self.assertIn("WAVEIRT", self.broker.positions)
        self.assertTrue(self.broker.positions["WAVEIRT"].explosive_partial_taken)

        protected = supervise_explosive_position(
            self.broker, "WAVEIRT", current_price=114.8,
            order_book=self.deep_book, fee_rate=0.0025, timestamp=3,
            return_5m_percent=0.2, orderbook_imbalance=1.2,
            protective_atr=0.5, minimum_locked_profit_percent=2.5,
            exit_slippage_rate=0.001,
        )
        self.assertEqual(protected["status"], "profit_protected")
        first_stop = Decimal(protected["stop_price"])
        self.assertGreater(first_stop, self.broker.positions["WAVEIRT"].average_entry_price)

        protected_again = supervise_explosive_position(
            self.broker, "WAVEIRT", current_price=114.7,
            order_book=self.deep_book, fee_rate=0.0025, timestamp=4,
            return_5m_percent=0.1, orderbook_imbalance=1.1,
            protective_atr=0.8, minimum_locked_profit_percent=2.5,
            exit_slippage_rate=0.001,
        )
        self.assertEqual(protected_again["status"], "profit_protected")
        second_stop = Decimal(protected_again["stop_price"])
        self.assertGreaterEqual(second_stop, first_stop)

        exit_book = {
            "bids": [[114, 100], [113, 100]],
            "asks": [[115, 100], [116, 100]],
        }
        stopped = supervise_position(
            self.broker, "WAVEIRT",
            current_price=float(second_stop) - 0.1,
            atr=0.5, support_price=100, confirmed_swing_low=100,
            order_book=exit_book, fee_rate=0.0025, timestamp=5,
            config=self.position_config,
        )
        self.assertEqual(stopped["status"], "exit_submitted")
        self.assertNotIn("WAVEIRT", self.broker.positions)

    def test_small_gain_without_reversal_is_not_forced_closed(self):
        position = self.broker.positions["WAVEIRT"]
        entry = float(position.average_entry_price)
        result = supervise_explosive_position(
            self.broker, "WAVEIRT", current_price=entry * 1.02,
            order_book=self.deep_book, fee_rate=0, timestamp=6,
            return_5m_percent=0.3, orderbook_imbalance=1.4,
        )
        self.assertEqual(result["decision"]["action"], "hold")
        self.assertIsNone(result["exit_order"])
        self.assertIn("WAVEIRT", self.broker.positions)


if __name__ == "__main__":
    unittest.main()
