import unittest
from unittest.mock import patch

from research.strategy_adapter import build_multitimeframe_signal_fn


def bars(count, interval, start=0, price=10000):
    rows = []
    for index in range(count):
        value = price + index
        rows.append({
            "time": start + index * interval,
            "open": value, "high": value * 1.01,
            "low": value * 0.99, "close": value,
            "volume": 100,
        })
    return rows


class StrategyAdapterTests(unittest.TestCase):
    def test_higher_timeframes_are_strictly_as_of_five_minute_close(self):
        five = bars(1, 300, start=7200)
        hourly = bars(3, 3600, start=3600)
        four_hour = bars(3, 14400, start=3600)
        callback = build_multitimeframe_signal_fn(
            candles_1h=hourly, candles_4h=four_hour, symbol="ABCIRT",
        )
        captured = {}

        def fake_analysis(**kwargs):
            captured.update(kwargs)
            return {"status": "insufficient_data", "setup": {"stage": "forming"},
                    "timeframes": {}}

        with patch("research.strategy_adapter.analyze_market_snapshot", side_effect=fake_analysis):
            result = callback("ABCIRT", five, five[-1])

        # The 5m bar closes at 3900. Hourly bar at 0 closes at 3600;
        # hourly bar at 3600 is still open. No 4h bar has closed yet.
        self.assertEqual([x["time"] for x in captured["candles_1h"]], [3600])
        self.assertEqual(captured["candles_4h"], [])
        self.assertEqual([x["time"] for x in captured["candles_5m"]], [3600])
        self.assertEqual(result["action"], "hold")
        self.assertFalse(result["order_book_available"])
        self.assertFalse(result["explosive_entry_evaluated"])

    def test_buy_confirmed_setup_becomes_only_a_replay_intent(self):
        five = bars(2, 300, start=300)
        callback = build_multitimeframe_signal_fn(
            candles_1h=bars(80, 3600),
            candles_4h=bars(80, 14400),
            symbol="ABCIRT",
        )
        with patch(
            "research.strategy_adapter.analyze_market_snapshot",
            return_value={"status": "ok", "setup": {"stage": "buy_confirmed"},
                          "timeframes": {}},
        ):
            result = callback("ABCIRT", five, five[-1])
        self.assertEqual(result["action"], "buy")
        self.assertEqual(result["reason"], "production_setup_buy_confirmed")
        self.assertEqual(result["decision_time"], 900)
        self.assertFalse(result["order_book_available"])

    def test_rejects_symbol_mismatch_and_non_irt_symbol(self):
        with self.assertRaises(ValueError):
            build_multitimeframe_signal_fn(
                candles_1h=[], candles_4h=[], symbol="BTCUSDT",
            )
        callback = build_multitimeframe_signal_fn(
            candles_1h=[], candles_4h=[], symbol="ABCIRT",
        )
        row = bars(1, 300)[0]
        with self.assertRaises(ValueError):
            callback("XYZIRT", [row], row)

    def test_open_higher_timeframe_candles_are_never_passed_to_analysis(self):
        five = bars(1, 300, start=5 * 3600)
        hourly = bars(1, 3600, start=5 * 3600)
        four_hour = bars(2, 14400, start=3600)
        callback = build_multitimeframe_signal_fn(
            candles_1h=hourly, candles_4h=four_hour, symbol="ABCIRT",
        )
        captured = {}

        def fake_analysis(**kwargs):
            captured.update(kwargs)
            return {"status": "insufficient_data", "setup": {"stage": "unknown"},
                    "timeframes": {}}

        with patch("research.strategy_adapter.analyze_market_snapshot", side_effect=fake_analysis):
            callback("ABCIRT", five, five[-1])
        # Five-minute close at 14400: hourly bar opened at 14400 is open;
        # 4h bar starting at 0 has just closed and is valid.
        self.assertEqual(captured["candles_1h"], [])
        self.assertEqual([x["time"] for x in captured["candles_4h"]], [3600])


if __name__ == "__main__":
    unittest.main()
