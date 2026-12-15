import unittest
from decimal import Decimal
from types import SimpleNamespace

from runtime.market_watch_handler import (
    MarketWatchEventError, process_market_watch_event, validate_market_watch_event,
)
from virtual_trader.paper_broker import PaperBroker


def watch_event(now_ms, **overrides):
    event = {
        "type": "market_watch",
        "sequence": 7,
        "stage": "early_watch",
        "symbol": "AAAIRT",
        "timestampMs": now_ms - 1000,
        "lastPriceToman": 12000,
        "returnsPercent": {"1m": 0.9, "3m": 1.4, "5m": 2.0},
        "relativeVolume1m": 2.1,
        "buyShare1m": 0.64,
        "entry_authorized": False,
    }
    event.update(overrides)
    return event


class FakeMarketClient:
    def __init__(self, *, markets=None):
        self.markets = markets if markets is not None else (
            SimpleNamespace(
                symbol="AAAIRT",
                price_toman=Decimal("12000"),
                day_change_percent=Decimal("1.2"),
            ),
        )
        self.calls = []

    async def get_toman_markets(self):
        self.calls.append(("markets",))
        return self.markets

    async def get_candles(self, symbol, resolution, count):
        self.calls.append(("candles", symbol, resolution, count))
        return []

    async def get_order_book(self, symbol):
        self.calls.append(("book", symbol))
        level = lambda price, quantity: SimpleNamespace(
            price_toman=Decimal(str(price)), quantity=Decimal(str(quantity))
        )
        return SimpleNamespace(
            spread_percent=Decimal("0.5"),
            bids=(level(11990, 1000),),
            asks=(level(12010, 1000),),
        )


class MarketWatchHandlerTests(unittest.IsolatedAsyncioTestCase):
    def test_realtime_paper_fill_messages_include_risk_stop_and_realized_pnl(self):
        from runtime.market_watch_handler import _fill_messages

        messages = _fill_messages([
            {
                "symbol": "AAAIRT",
                "action": "buy_filled",
                "quantity": "10",
                "average_fill_price": "12000",
                "stop_price": "11700",
                "strategy": "explosive",
                "position_value_toman": 120000,
                "risk_budget_toman": 100000,
                "estimated_loss_toman": 98000,
                "stop_diagnostics": {"actual_fill_stop_distance_percent": 2.5},
            },
            {
                "symbol": "AAAIRT",
                "action": "exit_submitted",
                "realized_pnl_delta_toman": "12500",
                "exit_order": {
                    "status": "filled",
                    "filled_quantity": "10",
                    "average_fill_price": "12250",
                    "fees_toman": "306.25",
                },
            },
            {
                "symbol": "AAAIRT",
                "action": "holding",
                "stop_update": {
                    "notify": True,
                    "previous_stop_price": "11700",
                    "new_stop_price": "11900",
                    "improvement_percent": 1.7094,
                    "trailing_active": True,
                },
            },
        ])
        self.assertEqual(len(messages), 3)
        self.assertIn("استراتژی ورود: موج انفجاری", messages[0])
        self.assertIn("فاصله از ورود: 2.5٪", messages[0])
        self.assertIn("هدف سود ثابت ندارد", messages[0])
        self.assertIn("سود/زیان تحقق‌یافته این خروج: 12500 تومان", messages[1])
        self.assertIn("حد جدید: 11900 تومان", messages[2])

    def test_rejects_stale_or_order_authorizing_stream_events(self):
        with self.assertRaises(MarketWatchEventError):
            validate_market_watch_event(watch_event(1_800_000_000_000, timestampMs=1), now_ms=1_800_000_000_000)
        with self.assertRaises(MarketWatchEventError):
            validate_market_watch_event(watch_event(1_800_000_000_000, entry_authorized=True), now_ms=1_800_000_000_000)

    async def test_rechecks_one_market_and_persists_paper_only_state(self):
        now = 1_800_000_000
        state = {
            "version": 4,
            "broker_snapshot": PaperBroker().snapshot(),
            "wave_states": {},
            "last_scanned_symbol": "ZZZIRT",
        }
        saved_payloads = []
        client = FakeMarketClient()
        env = SimpleNamespace(DB=object(), BALE_BOT_TOKEN="bot", BALE_CHAT_ID="chat")

        async def state_reader(database):
            return state

        async def state_writer(database, payload):
            saved_payloads.append(payload)
            return {"saved": True, "version": 5}

        async def bale_sender(message, **kwargs):
            return {"sent": True, "skipped": False}

        result = await process_market_watch_event(
            env,
            watch_event(now * 1000),
            market_client=client,
            state_reader=state_reader,
            state_writer=state_writer,
            analysis_fn=lambda **kwargs: {
                "status": "insufficient_data",
                "timeframes": {},
                "setup": {"stage": "watch"},
                "explosive_opportunity": {
                    "stage": "insufficient_data",
                    "reasons": ["داده کافی نیست"],
                },
            },
            wave_classifier=lambda symbol, analysis, previous_state=None, *, now: {
                "state": {"last_seen": now}, "alert": None,
            },
            bale_sender=bale_sender,
            now=now,
        )
        self.assertTrue(result["processed"])
        self.assertFalse(result["trading_enabled"])
        self.assertFalse(result["entry_authorized"])
        self.assertEqual(result["paper_orders_executed"], 0)
        self.assertEqual(result["state_version"], 5)
        self.assertEqual(len(saved_payloads), 1)
        self.assertEqual(saved_payloads[0]["expected_version"], 4)
        self.assertEqual(saved_payloads[0]["last_scanned_symbol"], "ZZZIRT")
        self.assertEqual(saved_payloads[0]["event_type"], "realtime_market_watch")
        self.assertEqual(
            saved_payloads[0]["event_metadata"]["stream_event_id"],
            f"nobitex-realtime:7:AAAIRT:{now * 1000 - 1000}",
        )
        self.assertEqual(
            [call[0] for call in client.calls],
            ["markets", "candles", "candles", "candles", "book"],
        )

    async def test_duplicate_stream_event_is_ignored_before_state_read(self):
        class DuplicateDB:
            def prepare(self, sql):
                self.sql = sql
                return self

            def bind(self, event_id):
                self.event_id = event_id
                return self

            async def first(self):
                return {"id": 99}

        async def forbidden_state_reader(database):
            raise AssertionError("duplicate must be detected before reading portfolio state")

        result = await process_market_watch_event(
            SimpleNamespace(DB=DuplicateDB()),
            watch_event(1_800_000_000_000),
            state_reader=forbidden_state_reader,
            now=1_800_000_000,
        )
        self.assertTrue(result["processed"])
        self.assertTrue(result["duplicate"])
        self.assertEqual(result["paper_orders_executed"], 0)
        self.assertFalse(result["trading_enabled"])

    async def test_ignores_market_that_is_no_longer_eligible_without_mutating_state(self):
        now = 1_800_000_000
        state = {
            "version": 0,
            "broker_snapshot": PaperBroker().snapshot(),
            "wave_states": {},
            "last_scanned_symbol": None,
        }
        writes = []
        client = FakeMarketClient(markets=())

        async def state_reader(database):
            return state

        async def state_writer(database, payload):
            writes.append(payload)
            return {"saved": True, "version": 1}

        result = await process_market_watch_event(
            SimpleNamespace(DB=object()),
            watch_event(now * 1000),
            market_client=client,
            state_reader=state_reader,
            state_writer=state_writer,
            now=now,
        )
        self.assertFalse(result["processed"])
        self.assertEqual(result["reason"], "market_not_eligible_or_closed")
        self.assertEqual(writes, [])


if __name__ == "__main__":
    unittest.main()
