import unittest
from virtual_trader.bale import format_event_message, send_bale_message


class FakeResponse:
    ok = True
    async def json(self):
        return {"ok": True}


class BaleTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_credentials_skips_without_network(self):
        result = await send_bale_message("hello", bot_token="", chat_id="")
        self.assertTrue(result["skipped"])
        self.assertFalse(result["sent"])

    async def test_successful_send_uses_injected_fetcher(self):
        calls = []
        async def fake_fetch(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()
        result = await send_bale_message("پیام آزمایشی", bot_token="secret",
                                         chat_id="123", fetcher=fake_fetch)
        self.assertTrue(result["sent"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("secret", str(result))

    def test_event_formatter_requires_message(self):
        self.assertEqual(format_event_message({"message": "سلام"}), "سلام")
        with self.assertRaises(ValueError):
            format_event_message({})


if __name__ == "__main__":
    unittest.main()
