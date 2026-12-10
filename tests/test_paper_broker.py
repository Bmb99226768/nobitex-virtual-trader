import unittest
from dataclasses import dataclass
from decimal import Decimal

from virtual_trader.paper_broker import BrokerError, PaperBroker


@dataclass
class Level:
    price_toman: str
    quantity: str


def book():
    return {
        "bids": [{"price_toman": "99", "quantity": "10"},
                 {"price_toman": "98", "quantity": "20"}],
        "asks": [{"price_toman": "101", "quantity": "5"},
                 {"price_toman": "102", "quantity": "20"}],
    }


class PaperBrokerTests(unittest.TestCase):
    def test_accepts_market_data_orderbook_level_objects(self):
        broker = PaperBroker()
        object_book = {
            "bids": [Level("99", "10"), Level("98", "20")],
            "asks": [Level("101", "5"), Level("102", "20")],
        }
        order = broker.submit_market_buy("BTCIRT", object_book, budget_toman=500,
                                         fee_rate=0, timestamp=1)
        self.assertGreater(Decimal(order["filled_quantity"]), 0)

    def test_market_buy_walks_asks_and_charges_fee(self):
        broker = PaperBroker()
        order = broker.submit_market_buy("BTCIRT", book(), budget_toman=1000,
                                         fee_rate="0.001", timestamp=100)
        self.assertIn(order["status"], {"filled", "partially_filled"})
        self.assertGreater(Decimal(order["filled_quantity"]), 0)
        self.assertLess(broker.cash, Decimal("5000000"))
        self.assertIn("BTCIRT", broker.positions)
        self.assertGreater(Decimal(order["fees_toman"]), 0)

    def test_market_sell_uses_bids_and_records_net_realized_pnl(self):
        broker = PaperBroker()
        broker.submit_market_buy("BTCIRT", book(), budget_toman=1000,
                                 fee_rate=0, timestamp=100)
        qty = broker.positions["BTCIRT"].quantity
        order = broker.submit_market_sell("BTCIRT", book(), quantity=qty,
                                          fee_rate="0.001", timestamp=200)
        self.assertEqual(order["status"], "filled")
        self.assertNotIn("BTCIRT", broker.positions)
        self.assertEqual(len(broker.closed_trades), 1)
        self.assertLess(broker.cash, Decimal("5000000"))

    def test_open_position_cap_is_enforced(self):
        broker = PaperBroker(max_positions=1)
        broker.submit_market_buy("BTCIRT", book(), budget_toman=500,
                                 fee_rate=0, timestamp=1)
        with self.assertRaises(BrokerError):
            broker.submit_market_buy("ETHIRT", book(), budget_toman=500,
                                     fee_rate=0, timestamp=2)

    def test_snapshot_restore_preserves_cash_positions_and_history(self):
        broker = PaperBroker()
        broker.submit_market_buy("BTCIRT", book(), budget_toman=1000,
                                 fee_rate=0, timestamp=10)
        restored = PaperBroker.restore(broker.snapshot())
        self.assertEqual(restored.cash, broker.cash)
        self.assertEqual(restored.positions["BTCIRT"].quantity,
                         broker.positions["BTCIRT"].quantity)
        self.assertEqual(restored.fills, broker.fills)

    def test_rejects_non_irt_and_crossed_books(self):
        broker = PaperBroker()
        with self.assertRaises(BrokerError):
            broker.submit_market_buy("BTCUSDT", book(), budget_toman=500,
                                     fee_rate=0, timestamp=1)
        crossed = {"bids": [[102, 1]], "asks": [[101, 1]]}
        with self.assertRaises(BrokerError):
            broker.submit_market_buy("BTCIRT", crossed, budget_toman=500,
                                     fee_rate=0, timestamp=1)

    def test_partial_fill_when_depth_is_insufficient(self):
        broker = PaperBroker()
        shallow = {"bids": [[99, 1]], "asks": [[101, 1]]}
        order = broker.submit_market_buy("BTCIRT", shallow, budget_toman=1000,
                                         fee_rate=0, timestamp=1)
        self.assertEqual(order["status"], "partially_filled")
        self.assertEqual(Decimal(order["filled_quantity"]), Decimal("1"))

    def test_partial_sells_are_aggregated_into_one_completed_trade(self):
        broker = PaperBroker()
        broker.submit_market_buy("BTCIRT", book(), budget_toman=1000,
                                 fee_rate=0, timestamp=100)
        initial_qty = broker.positions["BTCIRT"].quantity
        half = initial_qty / 2
        broker.submit_market_sell("BTCIRT", book(), quantity=half,
                                  fee_rate=0, timestamp=200)
        self.assertIn("BTCIRT", broker.positions)
        self.assertEqual(len(broker.closed_trades), 0)
        restored = PaperBroker.restore(broker.snapshot())
        remaining = restored.positions["BTCIRT"].quantity
        restored.submit_market_sell("BTCIRT", book(), quantity=remaining,
                                    fee_rate=0, timestamp=300)
        self.assertNotIn("BTCIRT", restored.positions)
        self.assertEqual(len(restored.closed_trades), 1)
        trade = restored.closed_trades[0]
        self.assertEqual(Decimal(trade["quantity"]), initial_qty)
        self.assertEqual(trade["partial_exit_count"], 1)


if __name__ == "__main__":
    unittest.main()
