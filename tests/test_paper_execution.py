import unittest
from decimal import Decimal

from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle
from virtual_trader.strategy import score_explosive_opportunity


def market_row(stage="explosive_entry_candidate"):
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
        "explosive_opportunity": {"stage": stage, "score": 5,
                              "entry_authorized": stage == "explosive_entry_candidate"},
        "swing_opportunity": {"stage": stage, "score": 80,
                              "entry_authorized": stage == "swing_entry_candidate"},
        "analysis": {
            "status": "ok",
            "timeframes": {
                "5m": {"status": "ok", "atr14": 100, "recent_candles": candles},
                "4h": {"status": "ok", "atr14": 240, "recent_candles": candles},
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
        self.assertEqual(broker.positions["AAAIRT"].strategy, "explosive")
        self.assertEqual(report["actions"][0]["entry_engine"], "explosive")
        self.assertEqual(report["actions"][0]["entry_timeframe"], "5m")
        self.assertEqual(report["risk_budget_per_trade_toman"], "100000.0")
        position = broker.positions["AAAIRT"]
        self.assertIsNotNone(position.stop_price)
        self.assertLess(position.stop_price, position.average_entry_price)
        self.assertLessEqual(position.total_entry_cost, Decimal("1666667"))
        diagnostics = report["actions"][0]["stop_diagnostics"]
        self.assertEqual(diagnostics["timeframe"], "5m")
        self.assertEqual(diagnostics["atr"], 100.0)
        self.assertEqual(diagnostics["support"], 11800.0)
        self.assertGreater(diagnostics["reference_stop_selected"], 0)
        self.assertGreater(diagnostics["reference_stop_distance_percent"], 0)
        self.assertGreaterEqual(diagnostics["actual_fill_stop_distance_percent"], 3.5)

    def test_minimum_initial_stop_distance_rejects_stops_above_entry(self):
        from virtual_trader.paper_execution import _enforce_minimum_initial_stop_distance

        self.assertAlmostEqual(
            _enforce_minimum_initial_stop_distance(14100, 14101.39, 3.5),
            13606.5,
            places=6,
        )
        self.assertAlmostEqual(
            _enforce_minimum_initial_stop_distance(14100, 13000, 3.5),
            13000,
        )

    def test_rejects_invalid_minimum_initial_stop_distance(self):
        with self.assertRaises(ValueError):
            PaperExecutionConfig(minimum_initial_stop_distance_percent=0)
        with self.assertRaises(ValueError):
            PaperExecutionConfig(minimum_initial_stop_distance_percent=50)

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
        self.assertEqual(report["actions"][0]["stop_guard"], "hard_stop_before_atr")
        self.assertEqual(report["actions"][0]["stop_trigger_price"], 89.0)
        self.assertEqual(report["actions"][0]["stop_trigger_source"], "full_position_bid_vwap")
        self.assertLess(float(report["actions"][0]["realized_pnl_toman"]), 0)
        self.assertLess(float(report["actions"][0]["realized_pnl_percent"]), 0)
        self.assertGreater(float(report["actions"][0]["exit_fees_toman"]), 0)

    def test_cash_rounding_never_creates_an_over_budget_paper_order(self):
        broker = PaperBroker()
        broker.cash = Decimal("499999.9999999999")
        report = execute_paper_cycle(
            broker, {"results": [market_row()]}, timestamp=10,
        )
        self.assertEqual(len(broker.positions), 1)
        self.assertGreaterEqual(broker.cash, Decimal("0"))
        self.assertEqual(report["paper_orders_executed"], 1)

    def test_existing_hard_stop_still_executes_when_atr_data_is_missing(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0.001, timestamp=1,
        )
        position = broker.positions["AAAIRT"]
        position.stop_price = Decimal("10000")
        row = market_row("watch")
        row["price_toman"] = "9000"
        row["analysis"]["timeframes"]["5m"]["atr14"] = None
        row["order_book"] = {
            "spread_percent": 0.2,
            "bids": [{"price_toman": "8990", "quantity": "10000"}],
            "asks": [{"price_toman": "9010", "quantity": "10000"}],
        }
        report = execute_paper_cycle(broker, {"results": [row]}, timestamp=2)
        self.assertNotIn("AAAIRT", broker.positions)
        self.assertEqual(report["actions"][0]["action"], "exit_submitted")
        self.assertLess(float(report["actions"][0]["realized_pnl_toman"]), 0)


    def test_explosive_exit_policy_runs_when_atr_or_support_data_is_missing(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0, timestamp=1,
        )
        position = broker.positions["AAAIRT"]
        position.strategy = "explosive"
        position.stop_price = Decimal("11000")
        position.initial_stop_price = Decimal("11000")
        position.high_watermark = Decimal("12500")

        row = market_row("watch")
        row["price_toman"] = "12480"
        row["analysis"]["timeframes"]["5m"]["atr14"] = None
        row["analysis"]["short_wave"] = {
            "fast_momentum": {"windows": {"5m": 0.2}}
        }
        row["order_book"] = {
            "spread_percent": 0.16,
            "bids": [{"price_toman": "12470", "quantity": "130"}],
            "asks": [{"price_toman": "12490", "quantity": "100"}],
        }

        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=2,
            config=PaperExecutionConfig(fee_rate=0),
        )

        self.assertEqual(report["paper_orders_executed"], 1)
        self.assertIn("AAAIRT", broker.positions)
        self.assertTrue(broker.positions["AAAIRT"].explosive_partial_taken)
        self.assertEqual(report["actions"][0]["action"], "exit_submitted")
        self.assertEqual(
            report["actions"][0]["exit_decision"]["action"], "partial_exit"
        )

    def test_candidate_without_explicit_engine_authorization_never_enters(self):
        broker = PaperBroker()
        row = market_row("watch")
        row["swing_opportunity"]["entry_authorized"] = False
        report = execute_paper_cycle(broker, {"results": [row]}, timestamp=10)
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(len(broker.positions), 0)

    def test_open_position_missing_from_scan_is_reported_not_silently_skipped(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy("AAAIRT", entry_book, budget_toman=500000,
                                 fee_rate=0.001, timestamp=1)
        broker.positions["AAAIRT"].stop_price = Decimal("10000")
        report = execute_paper_cycle(
            broker, {"results": [], "failures": [{"symbol": "AAAIRT", "error_type": "Timeout"}]},
            timestamp=2,
        )
        self.assertIn("AAAIRT", broker.positions)
        self.assertEqual(report["actions"][0]["action"], "monitoring_unavailable")
        self.assertEqual(report["errors"][0]["stage"], "position_monitoring")
        self.assertEqual(report["errors"][0]["error"], "market_snapshot_unavailable")

    def test_watch_candidate_never_opens_a_position(self):
        broker = PaperBroker()
        report = execute_paper_cycle(
            broker, {"results": [market_row("watch")]}, timestamp=10,
        )
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(len(broker.positions), 0)

    def test_explosive_candidate_enters_independently_of_ordinary_engine(self):
        broker = PaperBroker()
        row = market_row("watch")
        row["explosive_opportunity"] = {
            "stage": "explosive_entry_candidate",
            "score": 5,
            "entry_authorized": True,
        }
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=10,
        )
        self.assertEqual(report["paper_orders_executed"], 1)
        self.assertEqual(len(broker.positions), 1)
        self.assertEqual(broker.positions["AAAIRT"].strategy, "explosive")
        self.assertEqual(report["actions"][0]["entry_engine"], "explosive")
        self.assertEqual(report["risk_budget_per_trade_toman"], "100000.0")

    def test_explosive_analysis_authorization_flows_into_independent_paper_entry(self):
        broker = PaperBroker()
        row = market_row("watch")
        row["explosive_opportunity"] = score_explosive_opportunity(
            symbol="AAAIRT",
            price_toman=12000,
            day_change_percent=8.0,
            explosive_assessment={
                "stage": "explosive_candidate",
                "score": 5,
                "breakout": True,
                "live_short_impulse": True,
                "returns": {"5m": 0.8, "10m": 1.2, "15m": 2.0},
                "live_returns": {"5m": 0.8, "10m": 1.2, "15m": 2.0},
            },
            order_book={"spread_percent": 0.1},
        )
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=11,
            config=PaperExecutionConfig(fee_rate=0.001),
        )
        self.assertTrue(row["explosive_opportunity"]["entry_authorized"])
        self.assertEqual(report["paper_orders_executed"], 1)
        self.assertEqual(len(broker.positions), 1)
        self.assertEqual(broker.positions["AAAIRT"].strategy, "explosive")
        self.assertEqual(report["actions"][0]["entry_engine"], "explosive")

    def test_explosive_engine_keeps_its_tighter_spread_limit(self):
        broker = PaperBroker()
        row = market_row("watch")
        row["explosive_opportunity"] = {
            "stage": "explosive_entry_candidate",
            "score": 5,
            "entry_authorized": True,
        }
        row["order_book"]["spread_percent"] = 1.5
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=10,
        )
        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(len(broker.positions), 0)
        self.assertEqual(report["errors"][0]["stage"], "entry")
        self.assertIn("اسپرد", report["errors"][0]["reason"])

    def test_global_ranking_selects_best_three_not_scan_order(self):
        broker = PaperBroker()
        rows = []
        for symbol, score in (("AAAIRT", 2.5), ("BBBIRT", 5.5), ("CCCIRT", 4.0), ("DDDIRT", 3.0)):
            row = market_row()
            row["symbol"] = symbol
            row["explosive_opportunity"] = {
                "stage": "explosive_entry_candidate",
                "score": score,
                "entry_authorized": True,
            }
            rows.append(row)
        report = execute_paper_cycle(broker, {"results": rows}, timestamp=10)
        self.assertEqual(set(broker.positions), {"BBBIRT", "CCCIRT", "DDDIRT"})
        self.assertEqual(report["paper_orders_executed"], 3)

    def test_never_exceeds_three_open_positions(self):
        broker = PaperBroker(max_positions=3)
        rows = []
        for symbol in ("AAAIRT", "BBBIRT", "CCCIRT", "DDDIRT"):
            row = market_row()
            row["symbol"] = symbol
            row["explosive_opportunity"]["entry_authorized"] = True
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


    def test_capacity_full_records_reason_for_valid_explosive_candidate(self):
        broker = PaperBroker(max_positions=3)
        book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        for symbol in ("DOGEIRT", "DOTIRT", "SUIIRT"):
            broker.submit_market_buy(
                symbol, book, budget_toman=500000,
                fee_rate=0.001, timestamp=1,
            )

        row = market_row("watch")
        row["symbol"] = "BANKIRT"
        row["explosive_opportunity"] = {
            "stage": "explosive_entry_candidate",
            "score": 5,
            "entry_authorized": True,
        }
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=2,
            config=PaperExecutionConfig(fee_rate=0.001),
        )

        self.assertEqual(report["paper_orders_executed"], 0)
        self.assertEqual(set(broker.positions), {"DOGEIRT", "DOTIRT", "SUIIRT"})
        self.assertEqual(report["open_positions"], 3)
        self.assertEqual(len(report["entry_capacity_rejections"]), 1)
        rejection = report["entry_capacity_rejections"][0]
        self.assertEqual(rejection["symbol"], "BANKIRT")
        self.assertEqual(rejection["entry_engine"], "explosive")
        self.assertEqual(rejection["reason_code"], "max_open_positions_reached")
        self.assertEqual(rejection["open_position_count"], 3)
        self.assertEqual(rejection["max_open_positions"], 3)
        self.assertEqual(
            rejection["open_position_symbols"],
            ["DOGEIRT", "DOTIRT", "SUIIRT"],
        )


    def test_hard_stop_uses_executable_bid_vwap_when_last_trade_is_above_stop(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0, timestamp=1,
        )
        position = broker.positions["AAAIRT"]
        position.stop_price = Decimal("10000")
        row = market_row("watch")
        row["price_toman"] = "10100"
        row["order_book"] = {
            "spread_percent": 0.2,
            "bids": [{"price_toman": "9900", "quantity": "10000"}],
            "asks": [{"price_toman": "10110", "quantity": "10000"}],
        }
        report = execute_paper_cycle(broker, {"results": [row]}, timestamp=2)
        self.assertNotIn("AAAIRT", broker.positions)
        self.assertEqual(report["actions"][0]["stop_trigger_source"], "full_position_bid_vwap")
        self.assertEqual(report["actions"][0]["last_trade_price_at_trigger"], 10100.0)
        self.assertEqual(report["actions"][0]["stop_trigger_price"], 9900.0)

    def test_hard_stop_reports_unavailable_when_full_position_bid_depth_is_insufficient(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0, timestamp=1,
        )
        position = broker.positions["AAAIRT"]
        position.stop_price = Decimal("10000")
        row = market_row("watch")
        row["price_toman"] = "9900"
        row["order_book"] = {
            "spread_percent": 0.2,
            "bids": [{"price_toman": "9900", "quantity": "0.01"}],
            "asks": [{"price_toman": "9910", "quantity": "10000"}],
        }
        report = execute_paper_cycle(broker, {"results": [row]}, timestamp=2)
        self.assertIn("AAAIRT", broker.positions)
        self.assertEqual(report["actions"][0]["action"], "monitoring_unavailable")
        self.assertEqual(report["errors"][0]["error"], "insufficient_executable_bid_depth")

    def test_non_explosive_trade_takes_one_third_after_three_percent_net_profit(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0.001, timestamp=1,
        )
        position = broker.positions["AAAIRT"]
        position.strategy = "swing"
        position.stop_price = Decimal("11000")
        position.initial_stop_price = Decimal("11000")
        row = market_row("watch")
        row["price_toman"] = "12510"
        row["order_book"] = {
            "spread_percent": 0.16,
            "bids": [{"price_toman": "12500", "quantity": "10000"}],
            "asks": [{"price_toman": "12520", "quantity": "10000"}],
        }
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=2,
            config=PaperExecutionConfig(fee_rate=0.001, exit_slippage_rate=0.001),
        )
        self.assertIn("AAAIRT", broker.positions)
        self.assertTrue(broker.positions["AAAIRT"].partial_profit_taken)
        partial = next(x for x in report["actions"] if x["action"] == "partial_profit_submitted")
        self.assertGreaterEqual(partial["estimated_net_profit_percent"], 3.0)
        self.assertAlmostEqual(partial["requested_fraction"], 1 / 3)
        restored = PaperBroker.restore(broker.snapshot())
        self.assertTrue(restored.positions["AAAIRT"].partial_profit_taken)

    def test_swing_position_exits_after_five_days(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0.001, timestamp=1,
        )
        position = broker.positions["AAAIRT"]
        position.strategy = "swing"
        position.stop_price = Decimal("10000")
        position.initial_stop_price = Decimal("10000")
        row = market_row("watch")
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=1 + 5 * 86400,
            config=PaperExecutionConfig(fee_rate=0.001, swing_max_holding_days=5),
        )
        self.assertNotIn("AAAIRT", broker.positions)
        self.assertEqual(report["paper_orders_executed"], 1)
        time_exit = next(x for x in report["actions"] if x["action"] == "time_exit_submitted")
        self.assertEqual(time_exit["exit_reason"], "swing_max_holding_period")
        self.assertGreaterEqual(time_exit["holding_days"], 5.0)

    def test_swing_position_is_not_time_exited_before_five_days(self):
        broker = PaperBroker()
        entry_book = {
            "bids": [{"price_toman": "11990", "quantity": "10000"}],
            "asks": [{"price_toman": "12010", "quantity": "10000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=500000,
            fee_rate=0.001, timestamp=1,
        )
        broker.positions["AAAIRT"].strategy = "swing"
        row = market_row("watch")
        report = execute_paper_cycle(
            broker, {"results": [row]}, timestamp=1 + 4 * 86400,
            config=PaperExecutionConfig(fee_rate=0.001, swing_max_holding_days=5),
        )
        self.assertIn("AAAIRT", broker.positions)
        self.assertFalse(any(x.get("action") == "time_exit_submitted" for x in report["actions"]))

if __name__ == "__main__":
    unittest.main()
