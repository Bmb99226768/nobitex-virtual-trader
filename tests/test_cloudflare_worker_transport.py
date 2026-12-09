import unittest
from decimal import Decimal

from market_data.cloudflare_worker import (
    CloudflareNobitexPublicMarketData,
)
from market_data.nobitex_public import MarketDataError


NOW = 1_800_000_000


class AsyncFakeTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def __call__(self, url, params, timeout):
        self.calls.append((url, dict(params), timeout))
        for path, payload in self.responses.items():
            if url.endswith(path):
                return payload
        raise AssertionError(f"Unexpected URL: {url}")


class CloudflareAsyncAdapterTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, responses):
        transport = AsyncFakeTransport(responses)
        client = CloudflareNobitexPublicMarketData(
            transport=transport,
            clock=lambda: NOW,
        )
        return client, transport

    async def test_markets_reuse_shared_parser_and_rial_conversion(self):
        client, transport = self.make_client({
            "/market/stats": {
                "status": "ok",
                "stats": {
                    "doge-rls": {
                        "latest": "2500000",
                        "dayChange": "2.5",
                        "volumeSrc": "1",
                        "volumeDst": "300000000",
                    }
                },
            }
        })
        markets = await client.get_toman_markets()
        self.assertEqual(markets[0].price_toman, Decimal("250000"))
        self.assertEqual(transport.calls[0][1], {"dstCurrency": "rls"})

    async def test_candles_are_async_and_udf_prices_remain_toman(self):
        client, transport = self.make_client({
            "/market/udf/history": {
                "s": "ok",
                "t": [NOW - 3600],
                "o": ["20000"],
                "h": ["22000"],
                "l": ["19000"],
                "c": ["21000"],
                "v": ["3.5"],
            }
        })
        candles = await client.get_candles("btcirt", "60", count=10)
        self.assertEqual(candles[0].close_toman, Decimal("21000"))
        self.assertEqual(transport.calls[0][1]["to"], str(NOW))
        self.assertEqual(transport.calls[0][1]["countback"], "10")

    async def test_order_book_reuses_shared_validation(self):
        client, _ = self.make_client({
            "/v3/orderbook/BTCIRT": {
                "status": "ok",
                "lastUpdate": NOW * 1000,
                "lastTradePrice": "205000",
                "bids": [["200000", "1"]],
                "asks": [["210000", "1"]],
            }
        })
        book = await client.get_order_book("BTCIRT")
        self.assertEqual(book.bids[0].price_toman, Decimal("20000"))
        self.assertEqual(book.spread_toman, Decimal("1000"))

    async def test_rejects_non_toman_symbol_before_network_call(self):
        client, transport = self.make_client({})
        with self.assertRaises(ValueError):
            await client.get_order_book("BTCUSDT")
        self.assertEqual(transport.calls, [])

    async def test_invalid_api_payload_is_rejected(self):
        client, _ = self.make_client({"/market/stats": {"status": "error"}})
        with self.assertRaises(MarketDataError):
            await client.get_toman_markets()


if __name__ == "__main__":
    unittest.main()
