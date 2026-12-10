import unittest

from storage.d1_history_archive import (
    D1HistoryArchiveError, _validate_candle,
)


def candle(timestamp=300, **updates):
    row = {
        "time": timestamp, "open": 10000, "high": 10100,
        "low": 9900, "close": 10050, "volume": 12,
        "is_closed": True,
    }
    row.update(updates)
    return row


class D1HistoryArchiveValidationTests(unittest.TestCase):
    def test_normalizes_valid_closed_irt_candle(self):
        row = _validate_candle("BTCIRT", "5", candle())
        self.assertEqual(row["time"], 300)
        self.assertEqual(row["close"], "10050")

    def test_rejects_non_irt_symbol_and_unsupported_resolution(self):
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCUSDT", "5", candle())
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "1", candle())

    def test_rejects_open_candle(self):
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "5", candle(is_closed=False))

    def test_rejects_invalid_ohlc_and_negative_volume(self):
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "5", candle(low=11000))
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "5", candle(volume=-1))

    def test_rejects_fractional_timestamp_and_boolean_fields(self):
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "5", candle(timestamp=300.5))
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "5", candle(volume=True))

    def test_rejects_non_finite_values(self):
        with self.assertRaises(D1HistoryArchiveError):
            _validate_candle("BTCIRT", "5", candle(close=float("nan")))


if __name__ == "__main__":
    unittest.main()
