import unittest

from research.multimarket_history import download_market_bundle, download_market_sample


def row(timestamp, price=10000):
    return {
        "time": timestamp, "open": price, "high": price * 1.01,
        "low": price * 0.99, "close": price, "volume": 10,
        "is_closed": True,
    }


class MultiMarketHistoryTests(unittest.TestCase):
    def setUp(self):
        self.rows = {
            "5": [row(t) for t in range(300, 28801, 300)],
            "60": [row(t) for t in range(3600, 28801, 3600)],
            "240": [row(t) for t in range(14400, 28801, 14400)],
        }

    def fetch(self, symbol, resolution, count, to_timestamp, page):
        eligible = [r for r in self.rows[resolution] if r["time"] <= to_timestamp]
        end = len(eligible) - (page - 1) * count
        start = max(0, end - count)
        return eligible[start:end]

    def test_bundle_uses_one_end_time_and_builds_common_overlap(self):
        bundle = download_market_bundle(
            "ABCIRT", fetch_page=self.fetch, end_timestamp=28800,
            target_counts={"5": 96, "60": 8, "240": 2}, page_size=500,
        )
        self.assertTrue(bundle.complete)
        self.assertEqual(bundle.common_start, 14400)
        self.assertEqual(bundle.common_end, 29100)
        self.assertEqual(len(bundle.timeframes["5m"].candles), 96)
        self.assertEqual(len(bundle.timeframes["1h"].candles), 8)
        self.assertEqual(len(bundle.timeframes["4h"].candles), 2)

    def test_bundle_is_incomplete_if_one_timeframe_has_a_gap(self):
        broken = dict(self.rows)
        broken["60"] = [r for r in broken["60"] if r["time"] != 14400]

        def fetch(symbol, resolution, count, to_timestamp, page):
            eligible = [r for r in broken[resolution] if r["time"] <= to_timestamp]
            end = len(eligible) - (page - 1) * count
            start = max(0, end - count)
            return eligible[start:end]

        bundle = download_market_bundle(
            "ABCIRT", fetch_page=fetch, end_timestamp=28800,
            target_counts={"5": 96, "60": 7, "240": 2},
        )
        self.assertFalse(bundle.complete)
        self.assertTrue(bundle.timeframes["1h"].missing_intervals)

    def test_sample_isolates_symbol_failure_and_never_submits_orders(self):
        result = download_market_sample(
            ["ABCIRT", "BADUSDT", "XYZIRT"],
            fetch_page=self.fetch, end_timestamp=28800,
            target_counts={"5": 96, "60": 8, "240": 2},
        )
        self.assertIn("ABCIRT", result["markets"])
        self.assertIn("XYZIRT", result["markets"])
        self.assertIn("BADUSDT", result["errors"])
        self.assertEqual(result["real_orders_submitted"], 0)

    def test_duplicate_symbol_is_reported_as_error(self):
        result = download_market_sample(
            ["ABCIRT", "ABCIRT"], fetch_page=self.fetch,
            end_timestamp=28800, target_counts={"5": 96, "60": 8, "240": 2},
        )
        self.assertIn("ABCIRT", result["markets"])
        self.assertIn("ABCIRT", result["errors"])


if __name__ == "__main__":
    unittest.main()
