import unittest
from decimal import Decimal

from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle, assess_reward_room


def market_row(stage="entry_candidate", resistance_high=12600):
    candles = []
    for i in range(20):
        candles.append({
            "time": 1_000 + i * 300,
            "open": 11900, "high": 12050, "low": 11800,
            "close": 12000, "volume": 100,
        })
    return {
        "symbol": "AAAIRT",
        "price_toman": "12000",
        "ordinary_opportunity": {"stage": stage},
        "explosive_opportunity": {"stage": "watch"},
        "analysis": {
            "timeframes": {
                "5m": {"status": "ok", "atr14": 100, "recent_candles": candles},
                "4h": {"status": "ok", "recent_candles": [
                    {"time": 2000 + i * 14400, "open": 12000,
                     "high": resistance_high, "low": 11900,
                     "close": 12000, "volume": 100}
                    for i in range(20)
                ]},
            },
        },
        "order_book": {
            "spread_percent": 0.1,
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        },
    }


class PaperExecutionTests(unittest.TestCase):
    def test_confirmed_candidate_opens_risk_sized_paper_position(self):
        broker = PaperBroker()
        report = execute_paper_cycle(
            broker, {"results": [market_row()]}, timestamp=10,
            config=PaperExecutionConfig(fee_rate=0.001),
        )
        self.assertEqual(len(broker.positions), 1)
        self.assertEqual(report["paper_orders_executed"], 1)
        self.assertEqual(report["risk_budget_per_trade_toman"], "100000.0")
        position = broker.positions["AAAIRT"]
        self.assertIsNotNone(position.stop_price)
        self.assertLess(position.stop_price, position.average_entry_price)
        self.assertLessEqual(position.total_entry_cost, Decimal("1666667"))
        diagnostics = report["actions"][0]["stop_diagnostics"]
        self.assertEqual(diagnostics["atr_5m"], 100.0)
        self.assertEqual(diagnostics["support_5m"], 11800.0)
        self.assertEqual(diagnostics["atr_stop_candidate"], 11810.0)
        self.assertEqual(diagnostics["support_stop_candidate"], 11775.0)
        self.assertEqual(diagnostics["reference_stop_selected"], 11810.0)
        self.assertGreater(diagnostics["reference_stop_distance_toman"], 0)
        self.assertGreater(diagnostics["actual_fill_stop_distance_percent"], 0)
        self.assertAlmostEqual(
            diagnostics["actual_fill_stop_distance_atr"],
            diagnostics["actual_fill_stop_distance_toman"] / 100.0,
        )


    def test_nearby_four_hour_resistance_blocks_entry(self):
        broker = PaperBroker()
        report = execute_paper_cycle(
            broker, {"results": [market_row(resistance_high=12200)]},
            timestamp=10, config=PaperExecutionConfig(fee_rate=0.001),
        )
        self.assertEqual(len(broker.positions), 0)
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(report["actions"][0]["action"], "entry_blocked")
        self.assertLess(report["actions"][0]["reward_room"]["net_room_percent"], 4.0)

    def test_confirmed_four_hour_breakout_has_no_overhead_resistance_block(self):
        analysis = market_row()["analysis"]
        candles = analysis["timeframes"]["4h"]["recent_candles"]
        for candle in candles[:-1]:
            candle["high"] = 11900
            candle["close"] = 11880
        candles[-1]["high"] = 12060
        candles[-1]["close"] = 12040
        result = assess_reward_room(
            analysis, 12010, 11810,
            fee_rate=0.001, entry_slippage_rate=0.001,
            exit_slippage_rate=0.001,
        )
        self.assertTrue(result["eligible"])
        self.assertEqual(result["resistance_source"], "confirmed_4h_breakout")

    def test_missing_four_hour_resistance_history_fails_closed(self):
        broker = PaperBroker()
        row = market_row()
        row["analysis"]["timeframes"].pop("4h")
        report = execute_paper_cycle(broker, {"results": [row]}, timestamp=10)
        self.assertEqual(len(broker.positions), 0)
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(report["actions"][0]["action"], "entry_blocked")
        self.assertIn("۴ساعته", report["actions"][0]["reason"])

    def test_existing_position_is_closed_when_its_stop_is_hit(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0.001, timestamp=1,
        )
        broker.positions["AAAIRT"].stop_price = Decimal("100")
        row = market_row("watch")
        row["price_toman"] = "90"
        row["order_book"] = {
            "spread_percent": 2.2,
            "bids": [{"price_toman": "89", "quantity": "10000"}],
            "asks": [{"price_toman": "91", "quantity": "10000"}],
        }
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=2,
            config=PaperExecutionConfig(fee_rate=0.001),
        )
        self.assertNotIn("AAAIRT", broker.positions)
        self.assertEqual(report["paper_orders_executed"], 1)
        self.assertEqual(report["actions"][0]["action"], "exit_submitted")

    def test_watch_candidate_never_opens_a_position(self):
        broker = PaperBroker()
        report = execute_paper_cycle(
            broker, {"results": [market_row("watch")]}, timestamp=10,
        )
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(len(broker.positions), 0)

    def test_explosive_candidate_cannot_bypass_ordinary_buy_confirmation(self):
        broker = PaperBroker()
        row = market_row("watch")
        row["explosive_opportunity"] = {
            "stage": "explosive_entry_candidate",
            "score": 5,
            "entry_authorized": False,
        }
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=10,
        )
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(len(broker.positions), 0)
        self.assertEqual(report["actions"][0]["action"], "entry_blocked")
        self.assertEqual(report["actions"][0]["ordinary_stage"], "watch")

    def test_never_exceeds_three_open_positions(self):
        broker = PaperBroker(max_positions=3)
        rows = []
        for symbol in ("AAAIRT", "BBBIRT", "CCCIRT", "DDDIRT"):
            row = market_row()
            row["symbol"] = symbol
            rows.append(row)
        report = execute_paper_cycle(broker, {"results": rows}, timestamp=10)
        self.assertEqual(len(broker.positions), 3)
        self.assertEqual(report["open_positions"], 3)
        self.assertEqual(report["paper_orders_executed"], 3)

    def test_invalid_or_too_wide_book_blocks_entry(self):
        broker = PaperBroker()
        row = market_row()
        row["order_book"]["spread_percent"] = 3.0
        report = execute_paper_cycle(broker, {"results": [row]}, timestamp=10)
        self.assertEqual(len(broker.positions), 0)
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(report["errors"][0]["stage"], "entry")


if __name__ == "__main__":
    unittest.main()
