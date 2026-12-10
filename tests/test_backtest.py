import unittest

from research.backtest import BacktestConfig, replay_symbol


def bars(prices):
    rows = []
    for i, price in enumerate(prices):
        rows.append({
            "time": (i + 1) * 300, "open": price, "high": price * 1.01,
            "low": price * 0.99, "close": price, "volume": 100,
        })
    return rows


class BacktestTests(unittest.TestCase):
    def setUp(self):
        self.config = BacktestConfig(
            initial_cash=1_000_000, allocation_fraction=0.5,
            fee_rate=0.001, slippage_bps=10,
        )

    def test_signal_fills_on_next_open_not_signal_bar_close(self):
        data = bars([10000, 10000, 10000, 12000])
        seen = []

        def signal(symbol, history, current):
            seen.append((len(history), current["time"]))
            return {"action": "buy"} if len(history) == 2 else {"action": "hold"}

        result = replay_symbol("AAAIRT", data, signal_fn=signal, config=self.config)
        trade = result["trades"][0]
        self.assertEqual(trade["entry_time"], data[2]["time"])
        self.assertEqual(trade["entry_price_toman"], 10000 * 1.001)
        self.assertEqual(result["lookahead_protection"], "signal_at_close_fill_next_open")
        self.assertEqual(result["real_orders_submitted"], 0)

    def test_sell_signal_also_fills_next_open(self):
        data = bars([10000, 10000, 10000, 12000, 11000])
        calls = 0

        def signal(symbol, history, current):
            nonlocal calls
            calls += 1
            if len(history) == 2:
                return {"action": "buy"}
            if len(history) == 4:
                return {"action": "sell", "reason": "test exit"}
            return {"action": "hold"}

        result = replay_symbol("AAAIRT", data, signal_fn=signal, config=self.config)
        trade = result["trades"][0]
        self.assertEqual(trade["exit_time"], data[4]["time"])
        self.assertEqual(trade["exit_reason"], "test exit")

    def test_fees_and_slippage_reduce_net_result(self):
        data = bars([10000, 10000, 11000])
        result = replay_symbol(
            "AAAIRT", data,
            signal_fn=lambda s, h, c: {"action": "buy"} if len(h) == 1 else {"action": "hold"},
            config=self.config,
        )
        self.assertLess(result["metrics"]["net_return_percent"], 10)

    def test_discards_unfillable_last_bar_signal(self):
        data = bars([10000, 10000, 10000])
        result = replay_symbol(
            "AAAIRT", data,
            signal_fn=lambda s, h, c: {"action": "buy"} if len(h) == 3 else {"action": "hold"},
            config=self.config,
        )
        self.assertEqual(result["metrics"]["trade_count"], 0)

    def test_rejects_non_irt_and_bad_costs(self):
        with self.assertRaises(ValueError):
            replay_symbol("BTCUSDT", bars([100, 101]), signal_fn=lambda *x: {}, config=self.config)
        with self.assertRaises(ValueError):
            BacktestConfig(1000, 0.5, 1.0, 10)


if __name__ == "__main__":
    unittest.main()
