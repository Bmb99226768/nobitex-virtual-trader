import unittest
from virtual_trader.reporting import build_five_day_report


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

    def test_empty_period_is_reported_without_division_error(self):
        report = build_five_day_report(
            initial_capital=5000000, cash=5000000, closed_trades=[],
            open_positions=[], as_of=1796900000)
        self.assertIn("تعداد معاملات بسته‌شده: 0", report)
        self.assertIn("درصد برد: 0.0٪", report)


if __name__ == "__main__":
    unittest.main()
