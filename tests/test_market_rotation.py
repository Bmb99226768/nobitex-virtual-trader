import unittest
from types import SimpleNamespace

from runtime.market_rotation import select_rotating_batch


def markets(*symbols):
    return [SimpleNamespace(symbol=symbol) for symbol in symbols]


class MarketRotationTests(unittest.TestCase):
    def test_rotates_fairly_and_wraps_after_last_symbol(self):
        universe = markets("AIRT", "BIRT", "CIRT", "DIRT", "EIRT")
        first, cursor = select_rotating_batch(universe, batch_size=2)
        self.assertEqual([m.symbol for m in first], ["AIRT", "BIRT"])
        self.assertEqual(cursor, "BIRT")

        second, cursor = select_rotating_batch(
            universe, last_scanned_symbol=cursor, batch_size=2
        )
        self.assertEqual([m.symbol for m in second], ["CIRT", "DIRT"])
        self.assertEqual(cursor, "DIRT")

        third, cursor = select_rotating_batch(
            universe, last_scanned_symbol=cursor, batch_size=2
        )
        self.assertEqual([m.symbol for m in third], ["EIRT", "AIRT"])
        self.assertEqual(cursor, "AIRT")

    def test_open_positions_are_prioritized_without_duplicate_symbols(self):
        universe = markets("AIRT", "BIRT", "CIRT", "DIRT")
        selected, cursor = select_rotating_batch(
            universe, last_scanned_symbol="BIRT",
            priority_symbols=("DIRT", "AIRT"), batch_size=3,
        )
        self.assertEqual([m.symbol for m in selected], ["AIRT", "DIRT", "CIRT"])
        self.assertEqual(cursor, "CIRT")

    def test_ignores_non_irt_symbols_and_rejects_invalid_batch_size(self):
        universe = markets("AIRT", "BTCUSDT", "BIRT")
        selected, _ = select_rotating_batch(universe, batch_size=10)
        self.assertEqual([m.symbol for m in selected], ["AIRT", "BIRT"])
        with self.assertRaises(ValueError):
            select_rotating_batch(universe, batch_size=0)


if __name__ == "__main__":
    unittest.main()
