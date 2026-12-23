import unittest
from virtual_trader.reporting import build_five_day_report, build_trade_performance_metrics


class ReportingTests(unittest.TestCase):
    def test_open_pnl_is_separate_from_realized_pnl(self):
        report = build_five_day_report(
            initial_capital=5000000, cash=4500000,
            closed_trades=[{"realized_pnl_toman": "100000"},
                           {"realized_pnl_toman": "-20000"}],
            open_positions=[{"symbol": "BTCIRT", "quantity": "1",
                             "mark_price_toman": "600000",
                             "total_entry_cost_toman": "550000"}],
            equity_history=[5000000, 4900000, 4800000], as_of=1796900000)
        self.assertIn("سود/زیان خالص تحقق‌یافته پس از هزینه‌ها: 80,000 تومان", report)
        self.assertIn("سود/زیان تحقق‌نیافته موقعیت‌های باز: 50,000 تومان", report)
        self.assertIn("بیشترین افت سرمایه ثبت‌شده: 4.00٪", report)

    def test_engine_performance_is_reported_separately(self):
        report = build_five_day_report(
            initial_capital=5000000, cash=4900000,
            closed_trades=[
                {"strategy": "explosive", "realized_pnl_toman": "25000"},
                {"strategy": "explosive", "realized_pnl_toman": "-5000"},
                {"strategy": "swing", "realized_pnl_toman": "40000"},
            ],
            open_positions=[], as_of=1796900000,
        )
        self.assertIn("موتور انفجاری کوتاه‌مدت: 2 معامله؛ برد 1؛ باخت 1؛", report)
        self.assertIn("موتور روند ۲ تا ۵ روزه: 1 معامله؛ برد 1؛ باخت 0؛", report)

    def test_empty_period_is_reported_without_division_error(self):
        report = build_five_day_report(
            initial_capital=5000000, cash=5000000, closed_trades=[],
            open_positions=[], as_of=1796900000)
        self.assertIn("تعداد معاملات بسته‌شده: 0", report)
        self.assertIn("درصد برد: 0.0٪", report)

    def test_partial_realized_pnl_is_counted_without_closing_open_trade(self):
        report = build_five_day_report(
            initial_capital=5000000, cash=4900000,
            closed_trades=[{"realized_pnl_toman": "10000"}],
            open_positions=[{
                "symbol": "BTCIRT", "quantity": "1",
                "mark_price_toman": "600000",
                "total_entry_cost_toman": "550000",
                "realized_pnl_accumulated_toman": "25000",
            }],
            as_of=1796900000,
        )
        self.assertIn("سود/زیان خالص تحقق‌یافته پس از هزینه‌ها: 35,000 تومان", report)
        self.assertIn("تعداد معاملات بسته‌شده: 1", report)
        self.assertIn("تحقق‌یافته از خروج پله‌ای 25,000 تومان", report)


    def test_metrics_compare_average_win_and_loss_by_net_percent_and_expectancy(self):
        metrics = build_trade_performance_metrics([
            {"strategy": "explosive", "realized_pnl_toman": "20000",
             "allocated_entry_cost_toman": "100000"},
            {"strategy": "explosive", "realized_pnl_toman": "-10000",
             "allocated_entry_cost_toman": "100000"},
            {"strategy": "explosive", "realized_pnl_toman": "5000",
             "allocated_entry_cost_toman": "50000"},
        ])
        overall = metrics["overall"]
        self.assertEqual(overall["trades"], 3)
        self.assertAlmostEqual(overall["average_win_toman"], 12500)
        self.assertAlmostEqual(overall["average_loss_toman"], -10000)
        self.assertAlmostEqual(overall["average_win_percent"], 15)
        self.assertAlmostEqual(overall["average_loss_percent"], -10)
        self.assertAlmostEqual(overall["payoff_ratio"], 1.25)
        self.assertAlmostEqual(overall["break_even_win_rate_percent"], 44.444444, places=5)
        self.assertAlmostEqual(overall["expectancy_per_trade_toman"], 5000)
        self.assertAlmostEqual(overall["profit_factor"], 2.5)
        self.assertTrue(overall["average_win_exceeds_average_loss"])
        self.assertTrue(overall["positive_expectancy"])
        self.assertIn("explosive", metrics["by_engine"])

    def test_metrics_keep_unknown_engine_as_legacy_and_handle_no_losses(self):
        metrics = build_trade_performance_metrics([
            {"realized_pnl_toman": "100", "allocated_entry_cost_toman": "1000"},
        ])
        self.assertEqual(metrics["by_engine"]["legacy"]["trades"], 1)
        self.assertEqual(metrics["overall"]["profit_factor"], "infinite")
        self.assertIsNone(metrics["overall"]["average_loss_percent"])

    def test_performance_metrics_include_five_day_window_separately_from_all_time(self):
        metrics = build_trade_performance_metrics([
            {"strategy": "explosive", "timestamp": 2000000,
             "realized_pnl_toman": "1000", "allocated_entry_cost_toman": "10000"},
            {"strategy": "explosive", "timestamp": 1500000,
             "realized_pnl_toman": "-500", "allocated_entry_cost_toman": "10000"},
        ], as_of=2000000, lookback_days=5)
        self.assertEqual(metrics["overall"]["trades"], 2)
        self.assertEqual(metrics["last_5_days"]["overall"]["trades"], 1)
        self.assertEqual(metrics["last_5_days"]["by_engine"]["explosive"]["wins"], 1)

if __name__ == "__main__":
    unittest.main()
