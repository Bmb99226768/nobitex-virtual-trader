import unittest
from unittest.mock import patch
from decimal import Decimal

from market_data.nobitex_public import (
    MarketDataError,
    NobitexPublicMarketData,
    _default_transport,
)


NOW = 1_800_000_000


class FakeTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, params, timeout):
        self.calls.append((url, dict(params), timeout))
        for path, payload in self.responses.items():
            if url.endswith(path):
                return payload
        raise AssertionError(f"Unexpected URL: {url}")


class _FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class NobitexMarketDataTests(unittest.TestCase):
    @patch("urllib.request.urlopen")
    def test_default_transport_retries_transient_timeout_once(self, urlopen):
        urlopen.side_effect = [
            TimeoutError("temporary timeout"),
            _FakeResponse(b'{"status":"ok"}'),
        ]
        payload = _default_transport("https://example.test/market/stats", {}, 20.0)
        self.assertEqual(payload, {"status": "ok"})
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(
            [call.kwargs["timeout"] for call in urlopen.call_args_list],
            [20.0, 20.0],
        )

    def client(self, responses):
        return NobitexPublicMarketData(
            transport=FakeTransport(responses),
            clock=lambda: NOW,
        )

    def test_market_stats_filter_rls_and_convert_rial_to_toman(self):
        client = self.client({
            "/market/stats": {
                "status": "ok",
                "stats": {
                    "doge-rls": {
                        "latest": "2500000", "dayChange": "2.5",
                        "volumeSrc": "1.2", "volumeDst": "300000000",
                        "isClosed": False,
                    },
                    "cheap-rls": {
                        "latest": "10000", "dayChange": "0",
                        "volumeSrc": "2", "volumeDst": "20000",
                    },
                    "expensive-rls": {
                        "latest": "5000000", "dayChange": "0",
                        "volumeSrc": "2", "volumeDst": "20000",
                    },
                    "eth-usdt": {
                        "latest": "200000000", "dayChange": "1",
                        "volumeSrc": "2", "volumeDst": "20000",
                    },
                },
            }
        })
        markets = client.get_toman_markets()
        self.assertEqual(len(markets), 1)
        self.assertEqual(markets[0].symbol, "DOGEIRT")
        self.assertEqual(markets[0].price_toman, Decimal("250000"))
        self.assertEqual(markets[0].volume_quote_toman, Decimal("30000000"))

    def test_candles_validate_and_convert_prices(self):
        client = self.client({
            "/market/udf/history": {
                "s": "ok",
                "t": [NOW - 3600, NOW - 1800],
                "o": ["20000", "21000"],
                "h": ["22000", "23000"],
                "l": ["19000", "20500"],
                "c": ["21000", "22000"],
                "v": ["3.5", "4.5"],
            }
        })
        candles = client.get_candles("btcirt", "30", count=2)
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[0].open_toman, Decimal("20000"))
        self.assertEqual(candles[1].close_toman, Decimal("22000"))
        self.assertEqual(candles[1].volume, Decimal("4.5"))
        self.assertTrue(all(candle.is_closed for candle in candles))

    def test_no_data_returns_empty_tuple(self):
        client = self.client({"/market/udf/history": {"s": "no_data"}})
        self.assertEqual(client.get_candles("BTCIRT", "60"), ())

    def test_rejects_non_toman_symbol(self):
        client = self.client({})
        with self.assertRaises(ValueError):
            client.get_order_book("BTCUSDT")

    def test_order_book_converts_prices_and_calculates_spread(self):
        client = self.client({
            "/v3/orderbook/BTCIRT": {
                "status": "ok",
                "lastUpdate": NOW * 1000,
                "lastTradePrice": "205000",
                "bids": [["200000", "1.5"], ["199000", "2"]],
                "asks": [["210000", "0.5"], ["211000", "1"]],
            }
        })
        book = client.get_order_book("BTCIRT")
        self.assertEqual(book.bids[0].price_toman, Decimal("20000"))
        self.assertEqual(book.asks[0].price_toman, Decimal("21000"))
        self.assertEqual(book.spread_toman, Decimal("1000"))
        self.assertEqual(book.last_trade_price_toman, Decimal("20500"))

    def test_rejects_stale_order_book(self):
        client = self.client({
            "/v3/orderbook/BTCIRT": {
                "status": "ok",
                "lastUpdate": (NOW - 60) * 1000,
                "lastTradePrice": "205000",
                "bids": [["200000", "1"]],
                "asks": [["210000", "1"]],
            }
        })
        with self.assertRaises(MarketDataError):
            client.get_order_book("BTCIRT")

    def test_rejects_crossed_order_book(self):
        client = self.client({
            "/v3/orderbook/BTCIRT": {
                "status": "ok",
                "lastUpdate": NOW * 1000,
                "lastTradePrice": "205000",
                "bids": [["210000", "1"]],
                "asks": [["200000", "1"]],
            }
        })
        with self.assertRaises(MarketDataError):
            client.get_order_book("BTCIRT")

    def test_rejects_mismatched_candle_arrays(self):
        client = self.client({
            "/market/udf/history": {
                "s": "ok", "t": [NOW - 3600], "o": ["200000"],
                "h": ["220000"], "l": [], "c": ["210000"], "v": ["1"],
            }
        })
        with self.assertRaises(MarketDataError):
            client.get_candles("BTCIRT", "60")


if __name__ == "__main__":
    unittest.main()
