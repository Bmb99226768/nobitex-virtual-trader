import unittest
from decimal import Decimal
from types import SimpleNamespace

from market_data.nobitex_public import Candle, Market
from research.collect_research_sample import collect_sample


def make_series(kind, timestamps, base):
    price = float(base)
    rows = []
    for index, timestamp in enumerate(timestamps):
        if kind == "volatile":
            price *= 1.025 if index % 2 == 0 else 0.975
        elif kind == "trend":
            price *= 1.003
        else:
            price *= 1.0001 if index % 2 == 0 else 0.9999
        rows.append(Candle(
            timestamp, Decimal(str(price)), Decimal(str(price * 1.001)),
            Decimal(str(price * 0.999)), Decimal(str(price)),
            Decimal("100"), True,
        ))
    return tuple(rows)


class FakeClient:
    def __init__(self):
        self.markets = []
        self.data = {}
        for index, kind in enumerate(("volatile", "trend", "quiet")):
            for number in range(3):
                symbol = f"{kind[:3].upper()}{number}IRT"
                self.markets.append(Market(
                    symbol, Decimal("10000"), Decimal("0"), Decimal("100"),
                    Decimal(str(100000 - index * 1000 - number)), False,
                ))
                self.data[(symbol, "5")] = make_series(
                    kind, range(300, 150001, 300), 10000 + index * 1000,
                )
                self.data[(symbol, "60")] = make_series(
                    kind, range(3600, 147601, 3600), 10000 + index * 1000,
                )
                self.data[(symbol, "240")] = make_series(
                    kind, range(14400, 432001, 14400), 10000 + index * 1000,
                )

    def get_toman_markets(self):
        return tuple(self.markets)

    def get_candles(self, symbol, resolution, count, *, to_timestamp=None, page=1):
        rows = [r for r in self.data[(symbol, resolution)]
                if to_timestamp is None or r.timestamp <= to_timestamp]
        end = len(rows) - (page - 1) * count
        if end <= 0:
            return ()
        start = max(0, end - count)
        return tuple(rows[start:end])


class ResearchCollectorTests(unittest.TestCase):
    def test_collects_measured_groups_and_synchronized_bundles(self):
        result = collect_sample(
            candidate_limit=9, count_per_group=3, request_delay=0,
            candles_5m=30, candles_1h=30, candles_4h=30,
            client=FakeClient(), clock=lambda: 500000, sleep=lambda _: None,
        )
        self.assertEqual(len(result["markets"]), 9)
        self.assertEqual(len(result["selection"]["high_volatility"]), 3)
        self.assertEqual(len(result["selection"]["directional_trend"]), 3)
        self.assertEqual(len(result["selection"]["quiet_range"]), 3)
        self.assertTrue(all(x["complete"] for x in result["markets"].values()))
        self.assertEqual(result["metadata"]["real_orders_submitted"], 0)
        self.assertEqual(result["history_errors"], {})

    def test_rejects_candidate_limit_too_small(self):
        with self.assertRaises(ValueError):
            collect_sample(
                candidate_limit=8, count_per_group=3, request_delay=0,
                client=FakeClient(), sleep=lambda _: None,
            )


if __name__ == "__main__":
    unittest.main()
