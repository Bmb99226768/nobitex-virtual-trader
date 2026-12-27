import unittest
from unittest.mock import AsyncMock, patch

from runtime.market_watch_pause import market_watch_entry_paused

from worker_utils import request_path


class WorkerRequestPathTests(unittest.TestCase):
    def test_root_url(self):
        self.assertEqual(request_path("https://example.workers.dev/"), "/")

    def test_root_url_without_trailing_slash(self):
        self.assertEqual(request_path("https://example.workers.dev"), "/")

    def test_smoke_path(self):
        self.assertEqual(request_path("https://example.workers.dev/smoke"), "/smoke")

    def test_query_string_is_not_part_of_path(self):
        self.assertEqual(
            request_path("https://example.workers.dev/smoke?debug=1"),
            "/smoke",
        )

    def test_trailing_slash_is_normalized(self):
        self.assertEqual(request_path("https://example.workers.dev/smoke/"), "/smoke")


class PauseRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_position_watch_skips_pause_query_so_exits_keep_running(self):
        database = object()
        with patch("runtime.market_watch_pause.read_trader_paused", new_callable=AsyncMock) as read_paused:
            result = await market_watch_entry_paused(
                database, {"type": "position_watch", "stage": "position_tick"}
            )

        self.assertFalse(result)
        read_paused.assert_not_awaited()

    async def test_market_watch_still_obeys_durable_pause_switch(self):
        database = object()
        with patch("runtime.market_watch_pause.read_trader_paused", new_callable=AsyncMock) as read_paused:
            read_paused.return_value = True
            result = await market_watch_entry_paused(
                database, {"type": "market_watch", "stage": "early_watch"}
            )

        self.assertTrue(result)
        read_paused.assert_awaited_once_with(database)

    async def test_invalid_event_does_not_read_pause_state_before_validation(self):
        with patch("runtime.market_watch_pause.read_trader_paused", new_callable=AsyncMock) as read_paused:
            result = await market_watch_entry_paused(object(), {"type": "unknown"})

        self.assertFalse(result)
        read_paused.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
