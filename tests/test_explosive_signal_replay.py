import unittest
from research.explosive_signal_replay import _forward_outcomes, replay_explosive_watch


def flat_rows(count=160, price=50000.0):
    return [{
        "time": (i + 1) * 300, "open": price, "high": price * 1.001,
        "low": price * 0.999, "close": price, "volume": 100.0,
        "is_closed": True,
    } for i in range(count)]


class ExplosiveSignalReplayTests(unittest.TestCase):
    def test_forward_outcomes_only_use_bars_after_decision(self):
        rows = flat_rows(160)
        rows[73]["high"] = rows[72]["close"] * 1.06
        outcome = _forward_outcomes(rows, 72)
        self.assertGreaterEqual(outcome["mfe_2h"], 5.0)
        self.assertTrue(outcome["strong_continuation"])

    def test_replay_labels_flat_market_without_fabricating_book_data(self):
        report = replay_explosive_watch({
            "TESTIRT": {"timeframes": {"5m": {"candles": flat_rows()}}}
        })
        self.assertGreater(report["evaluations"], 0)
        self.assertEqual(report["stage_counts"].get("quiet"), report["evaluations"])
        self.assertFalse(report["historical_order_book_available"])
        self.assertFalse(report["profitability_backtest"])
        self.assertEqual(report["real_orders_submitted"], 0)

    def test_rejects_non_positive_scan_interval(self):
        with self.assertRaises(ValueError):
            replay_explosive_watch({}, scan_every_bars=0)


if __name__ == "__main__":
    unittest.main()
