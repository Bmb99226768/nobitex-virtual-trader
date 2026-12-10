import unittest

from research.sample_selection import select_behavioral_sample


def series(kind, base=10000, count=60):
    rows = []
    price = float(base)
    for index in range(count):
        if kind == "volatile":
            price *= 1.025 if index % 2 == 0 else 0.975
        elif kind == "trend":
            price *= 1.003
        else:
            price *= 1.0001 if index % 2 == 0 else 0.9999
        rows.append({
            "time": (index + 1) * 300,
            "open": price, "high": price * 1.001,
            "low": price * 0.999, "close": price, "volume": 100,
            "is_closed": True,
        })
    return rows


class SampleSelectionTests(unittest.TestCase):
    def test_selects_disjoint_measured_behavior_groups(self):
        data = {}
        for index in range(3):
            data[f"VOL{index}IRT"] = series("volatile", 10000 + index * 100)
            data[f"TRE{index}IRT"] = series("trend", 20000 + index * 100)
            data[f"QUI{index}IRT"] = series("quiet", 30000 + index * 100)
        data["BADUSDT"] = series("volatile")
        result = select_behavioral_sample(data, count_per_group=3)
        high = result["high_volatility"]
        trend = result["directional_trend"]
        quiet = result["quiet_range"]
        symbols = [x["symbol"] for group in result.values() for x in group]
        self.assertEqual(len(symbols), 9)
        self.assertEqual(len(set(symbols)), 9)
        self.assertTrue(all(x["symbol"].startswith("VOL") for x in high))
        self.assertTrue(all(x["symbol"].startswith("TRE") for x in trend))
        self.assertTrue(all(x["symbol"].startswith("QUI") for x in quiet))
        self.assertGreater(
            sum(x["realized_daily_volatility_percent"] for x in high) / 3,
            sum(x["realized_daily_volatility_percent"] for x in quiet) / 3,
        )
        self.assertGreater(
            sum(x["directional_efficiency"] for x in trend) / 3,
            sum(x["directional_efficiency"] for x in quiet) / 3,
        )

    def test_requires_enough_valid_irt_markets(self):
        with self.assertRaises(ValueError):
            select_behavioral_sample(
                {"AAAIRT": series("trend"), "BBBUSDT": series("volatile")},
                count_per_group=1,
            )

    def test_rejects_invalid_group_size(self):
        with self.assertRaises(ValueError):
            select_behavioral_sample({}, count_per_group=0)


if __name__ == "__main__":
    unittest.main()
