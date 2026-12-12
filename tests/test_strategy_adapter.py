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
            assumed_spread_percent=0.5,
        )
        captured = {}

        def fake_analysis(**kwargs):
            captured.update(kwargs)
            return {"status": "insufficient_data", "setup": {"stage": "forming"},
                    "timeframes": {}}

        with patch("research.strategy_adapter.analyze_market_snapshot", side_effect=fake_analysis):
            result = callback("ABCIRT", five, five[-1])

        # The 5m bar closes at 7500. Hourly bar at 3600 has closed;
        # hourly bar at 7200 is still open. No 4h bar has closed yet.
        self.assertEqual([x["time"] for x in captured["candles_1h"]], [3600])
        self.assertEqual(captured["candles_4h"], [])
        self.assertEqual([x["time"] for x in captured["candles_5m"]], [7200])
        self.assertEqual(result["action"], "hold")
        self.assertFalse(result["order_book_available"])
        self.assertFalse(result["explosive_entry_evaluated"])
        self.assertEqual(result["assumed_spread_percent"], 0.5)

    def test_buy_confirmed_setup_still_requires_production_entry_gate(self):
        five = bars(2, 300, start=300)
        callback = build_multitimeframe_signal_fn(
            candles_1h=bars(80, 3600),
            candles_4h=bars(80, 14400),
            symbol="ABCIRT",
            assumed_spread_percent=0.5,
        )
        analysis = {"status": "ok", "setup": {"stage": "buy_confirmed"},
                    "timeframes": {}}
        with patch("research.strategy_adapter.analyze_market_snapshot", return_value=analysis):
            with patch("research.strategy_adapter.score_opportunity",
                       return_value={"stage": "watch", "score": 70, "reasons": ["volume gate"]}):
                blocked = callback("ABCIRT", five, five[-1])
            with patch("research.strategy_adapter.score_opportunity",
                       return_value={"stage": "entry_candidate", "score": 85, "reasons": ["approved"]}):
                approved = callback("ABCIRT", five, five[-1])

        self.assertEqual(blocked["action"], "hold")
        self.assertEqual(blocked["opportunity_stage"], "watch")
        self.assertEqual(approved["action"], "buy")
        self.assertEqual(approved["opportunity_stage"], "entry_candidate")
        self.assertEqual(approved["reason"], "production_opportunity_entry_candidate")
        self.assertFalse(approved["order_book_available"])

    def test_spread_assumption_must_be_explicit_and_within_limit(self):
        with self.assertRaises(TypeError):
            build_multitimeframe_signal_fn(
                candles_1h=[], candles_4h=[], symbol="ABCIRT",
            )
        for value in (-0.1, 2.01, float("nan")):
            with self.assertRaises(ValueError):
                build_multitimeframe_signal_fn(
                    candles_1h=[], candles_4h=[], symbol="ABCIRT",
                    assumed_spread_percent=value,
                )

    def test_rejects_symbol_mismatch_and_non_irt_symbol(self):
        with self.assertRaises(ValueError):
            build_multitimeframe_signal_fn(
                candles_1h=[], candles_4h=[], symbol="BTCUSDT",
                assumed_spread_percent=0.5,
            )
        callback = build_multitimeframe_signal_fn(
            candles_1h=[], candles_4h=[], symbol="ABCIRT",
            assumed_spread_percent=0.5,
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
            assumed_spread_percent=0.5,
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
