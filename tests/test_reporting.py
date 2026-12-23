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
        self.assertIn("موتور انفجاری کوتاه‌مدت: 2 معامله، 1 برد، سود/زیان خالص 20,000 تومان", report)
        self.assertIn("موتور روند ۲ تا ۵ روزه: 1 معامله، 1 برد، سود/زیان خالص 40,000 تومان", report)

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


if __name__ == "__main__":
    unittest.main()
