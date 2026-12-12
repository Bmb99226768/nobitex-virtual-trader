import unittest

from research.nobitex_history import (
    HistoricalDataError, download_history, find_missing_intervals,
)


def candle(timestamp, close=10000, **extra):
    row = {
        "time": timestamp, "open": close, "high": close * 1.01,
        "low": close * 0.99, "close": close, "volume": 10,
        "is_closed": True,
    }
    row.update(extra)
    return row


class NobitexHistoryTests(unittest.TestCase):
    def test_paginates_backwards_and_returns_chronological_rows(self):
        rows = [candle(t) for t in (300, 600, 900, 1200, 1500)]
        calls = []

        def fetch(symbol, resolution, count, to_timestamp, page):
            calls.append((to_timestamp, page))
            eligible = [row for row in rows if row["time"] <= to_timestamp]
            end = len(eligible) - (page - 1) * count
            if end <= 0:
                return ()
            start = max(0, end - count)
            return eligible[start:end]

        result = download_history(
            "abcIRT", "5", 5, fetch_page=fetch, page_size=2,
            end_timestamp=1500,
        )
        self.assertEqual([x["time"] for x in result.candles], [300, 600, 900, 1200, 1500])
        self.assertEqual(result.pages_fetched, 3)
        self.assertEqual(calls, [(1500, 1), (1500, 2), (1500, 3)])
        self.assertTrue(result.complete)
        self.assertEqual(result.missing_intervals, ())
        self.assertEqual(result.termination_reason, "target_reached")
        self.assertEqual([x["new_unique_count"] for x in result.page_diagnostics], [2, 2, 1])

    def test_short_api_history_has_explicit_empty_page_reason(self):
        rows = [candle(t) for t in (300, 600, 900)]

        def fetch(symbol, resolution, count, to_timestamp, page):
            eligible = [row for row in rows if row["time"] <= to_timestamp]
            end = len(eligible) - (page - 1) * count
            if end <= 0:
                return ()
            start = max(0, end - count)
            return eligible[start:end]

        result = download_history(
            "abcIRT", "5", 5, fetch_page=fetch, page_size=2,
            end_timestamp=900,
        )
        self.assertEqual(len(result.candles), 3)
        self.assertFalse(result.complete)
        self.assertEqual(result.termination_reason, "api_returned_empty_page")
        self.assertEqual(result.page_diagnostics[-1]["result"], "empty_page")

    def test_identical_duplicate_rows_are_deduplicated(self):
        duplicate = candle(300)
        result = download_history(
            "ABCIRT", "5", 2,
            fetch_page=lambda *args: [duplicate, dict(duplicate)],
            page_size=2, end_timestamp=900,
        )
        self.assertEqual(len(result.candles), 1)
        self.assertFalse(result.complete)

    def test_incomplete_candles_are_excluded(self):
        rows = [candle(300), candle(600, is_closed=False), candle(900)]
        result = download_history(
            "ABCIRT", "5", 2,
            fetch_page=lambda *args: rows,
            page_size=3, end_timestamp=900,
        )
        self.assertEqual([x["time"] for x in result.candles], [300, 900])
        self.assertEqual(result.missing_intervals, ((600, 600),))
        self.assertFalse(result.complete)

    def test_missing_intervals_are_reported_not_filled(self):
        gaps = find_missing_intervals([candle(300), candle(900)], "5")
        self.assertEqual(gaps, ((600, 600),))

    def test_conflicting_duplicate_is_rejected(self):
        first = candle(300, close=10000)
        second = candle(300, close=10100)
        with self.assertRaises(HistoricalDataError):
            download_history(
                "ABCIRT", "5", 2,
                fetch_page=lambda *a: [first, second],
                end_timestamp=900,
            )

    def test_rejects_non_irt_symbol_and_invalid_resolution(self):
        with self.assertRaises(ValueError):
            download_history(
                "BTCUSDT", "5", 2, fetch_page=lambda *a: [],
                end_timestamp=1000,
            )
        with self.assertRaises(ValueError):
            download_history(
                "ABCIRT", "2", 2, fetch_page=lambda *a: [],
                end_timestamp=1000,
            )

    def test_rejects_invalid_ohlc(self):
        bad = candle(300)
        bad["low"] = 11000
        with self.assertRaises(HistoricalDataError):
            download_history(
                "ABCIRT", "5", 2, fetch_page=lambda *a: [bad],
                end_timestamp=1000,
            )

    def test_public_client_uses_explicit_historical_to_timestamp(self):
        from market_data.nobitex_public import NobitexPublicMarketData
        captured = {}

        def transport(url, params, timeout):
            captured.update(params)
            return {
                "s": "ok", "t": [3600], "o": [10000], "h": [10100],
                "l": [9900], "c": [10050], "v": [12],
            }

        client = NobitexPublicMarketData(transport=transport, clock=lambda: 5000)
        candles = client.get_candles("ABCIRT", "5", 1, to_timestamp=4000)
        self.assertEqual(captured["to"], "4000")
        self.assertEqual(captured["countback"], "1")
        self.assertEqual(captured["page"], "1")
        self.assertEqual(candles[0].close_toman, 10050)

    def test_public_client_rejects_invalid_historical_to_timestamp(self):
        from market_data.nobitex_public import NobitexPublicMarketData
        client = NobitexPublicMarketData(transport=lambda *args: {}, clock=lambda: 5000)
        with self.assertRaises(ValueError):
            client.get_candles("ABCIRT", "5", 10, to_timestamp=True)


if __name__ == "__main__":
    unittest.main()
