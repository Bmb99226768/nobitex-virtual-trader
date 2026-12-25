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


async def _sent_bale():
    return {"sent": True, "skipped": False}


class MarketWatchHandlerTests(unittest.IsolatedAsyncioTestCase):
    def test_accepts_position_watch_event_without_entry_authorization(self):
        event = watch_event(1_800_000_000_000, type="position_watch", stage="position_tick")
        self.assertEqual(validate_market_watch_event(event, now_ms=1_800_000_000_000), "AAAIRT")

    def test_rejects_stale_or_order_authorizing_stream_events(self):
        with self.assertRaises(MarketWatchEventError):
            validate_market_watch_event(watch_event(1_800_000_000_000, timestampMs=1), now_ms=1_800_000_000_000)
        with self.assertRaises(MarketWatchEventError):
            validate_market_watch_event(watch_event(1_800_000_000_000, entry_authorized=True), now_ms=1_800_000_000_000)
        with self.assertRaises(MarketWatchEventError):
            validate_market_watch_event(watch_event(1_800_000_000_000, lastPriceToman=0), now_ms=1_800_000_000_000)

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

        bale_messages = []

        async def bale_sender(message, **kwargs):
            bale_messages.append(message)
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
                "state": {"last_seen": now},
                "alert": {"type": "wave_start", "message": "هشدار اولیه روند صعودی"},
            },
            bale_sender=bale_sender,
            now=now,
        )
        self.assertTrue(result["processed"])
        self.assertFalse(result["trading_enabled"])
        self.assertFalse(result["entry_authorized"])
        self.assertEqual(result["paper_orders_executed"], 0)
        self.assertEqual(result["state_version"], 5)
        self.assertEqual(result["bale_messages_sent"], 1)
        self.assertEqual(bale_messages, ["هشدار اولیه روند صعودی"])
        self.assertEqual(len(saved_payloads), 1)
        self.assertEqual(saved_payloads[0]["expected_version"], 4)
        self.assertEqual(saved_payloads[0]["last_scanned_symbol"], "ZZZIRT")
        self.assertEqual(saved_payloads[0]["event_type"], "realtime_market_watch")
        self.assertEqual(
            saved_payloads[0]["event_metadata"]["stream_event_id"],
            f"nobitex-realtime:market_watch:7:AAAIRT:{now * 1000 - 1000}",
        )
        self.assertEqual(
            [call[0] for call in client.calls],
            ["markets", "candles", "candles", "candles", "book"],
        )

    async def test_market_watch_uses_stream_last_trade_price_not_stale_market_stats(self):
        now = 1_800_000_000
        state = {
            "version": 1,
            "broker_snapshot": PaperBroker().snapshot(),
            "wave_states": {},
            "last_scanned_symbol": None,
        }
        client = FakeMarketClient()
        observed = {}

        async def state_reader(database):
            return state

        async def state_writer(database, payload):
            return {"saved": True, "version": 2}

        def analysis_fn(**kwargs):
            observed["live_price"] = float(kwargs["live_price"])
            return {
                "status": "insufficient_data",
                "timeframes": {},
                "setup": {"stage": "watch"},
                "explosive_opportunity": {"stage": "watch", "entry_authorized": False},
            }

        event = watch_event(now * 1000, lastPriceToman=12345)
        result = await process_market_watch_event(
            SimpleNamespace(DB=object()), event,
            market_client=client,
            state_reader=state_reader,
            state_writer=state_writer,
            analysis_fn=analysis_fn,
            now=now,
        )
        self.assertTrue(result["processed"])
        self.assertEqual(observed["live_price"], 12345.0)
        self.assertEqual(client.markets[0].price_toman, Decimal("12000"))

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


    async def test_position_watch_reaches_real_exit_execution_for_open_position(self):
        now = 1_800_000_000
        broker = PaperBroker()
        entry_book = {
            "bids": [[11990, 1000]],
            "asks": [[12010, 1000]],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=100000,
            fee_rate=0, timestamp=now - 100,
        )
        position = broker.positions["AAAIRT"]
        position.stop_price = Decimal("11500")
        state = {
            "version": 8,
            "broker_snapshot": broker.snapshot(),
            "wave_states": {},
            "last_scanned_symbol": None,
        }
        saved = []

        class StopTriggeredMarketClient(FakeMarketClient):
            async def get_order_book(self, symbol):
                self.calls.append(("book", symbol))
                level = lambda price, quantity: SimpleNamespace(
                    price_toman=Decimal(str(price)), quantity=Decimal(str(quantity))
                )
                return SimpleNamespace(
                    spread_percent=Decimal("0.5"),
                    bids=(level(11000, 1000),),
                    asks=(level(11020, 1000),),
                )

        async def state_reader(database):
            return state

        async def state_writer(database, payload):
            saved.append(payload)
            return {"saved": True, "version": 9}

        result = await process_market_watch_event(
            SimpleNamespace(DB=object()),
            watch_event(
                now * 1000, type="position_watch", stage="position_tick",
                lastPriceToman=11010,
            ),
            market_client=StopTriggeredMarketClient(),
            state_reader=state_reader,
            state_writer=state_writer,
            analysis_fn=lambda **kwargs: {
                "status": "insufficient_data",
                "timeframes": {},
                "setup": {"stage": "watch"},
            },
            bale_sender=lambda *args, **kwargs: _sent_bale(),
            now=now,
        )

        self.assertTrue(result["processed"])
        self.assertFalse(result["trading_enabled"])
        self.assertFalse(result["entry_authorized"])
        self.assertEqual(result["event_type"], "position_watch")
        self.assertEqual(result["paper_orders_executed"], 1)
        self.assertEqual(result["paper_actions"][0]["action"], "exit_submitted")
        self.assertEqual(
            result["paper_actions"][0]["stop_trigger_source"],
            "full_position_bid_vwap",
        )
        self.assertEqual(result["open_position_symbols"], [])
        self.assertEqual(len(saved), 1)
        restored = PaperBroker.restore(saved[0]["broker_snapshot"])
        self.assertNotIn("AAAIRT", restored.positions)
        self.assertEqual(len(restored.closed_trades), 1)

    async def test_position_watch_only_manages_existing_position_and_never_opens_new_one(self):
        now = 1_800_000_000
        broker = PaperBroker()
        entry_book = {
            "bids": [[11990, 1000]],
            "asks": [[12010, 1000]],
        }
        broker.submit_market_buy(
            "AAAIRT", entry_book, budget_toman=100000,
            fee_rate=0, timestamp=now - 100,
        )
        state = {
            "version": 2,
            "broker_snapshot": broker.snapshot(),
            "wave_states": {},
            "last_scanned_symbol": None,
        }
        saved = []
        client = FakeMarketClient()

        async def state_reader(database):
            return state

        async def state_writer(database, payload):
            saved.append(payload)
            return {"saved": True, "version": 3}

        result = await process_market_watch_event(
            SimpleNamespace(DB=object()),
            watch_event(now * 1000, type="position_watch", stage="position_tick"),
            market_client=client,
            state_reader=state_reader,
            state_writer=state_writer,
            analysis_fn=lambda **kwargs: {
                "status": "ok",
                "timeframes": {},
                "setup": {"stage": "buy_confirmed"},
                "explosive_opportunity": {
                    "stage": "explosive_entry_candidate", "entry_authorized": True,
                },
                "swing_opportunity": {
                    "stage": "swing_entry_candidate", "entry_authorized": True,
                },
            },
            now=now,
        )
        self.assertTrue(result["processed"])
        self.assertEqual(result["event_type"], "position_watch")
        self.assertEqual(result["paper_orders_executed"], 0)
        self.assertEqual(result["open_position_symbols"], ["AAAIRT"])
        self.assertEqual(len(saved), 1)
        restored = PaperBroker.restore(saved[0]["broker_snapshot"])
        self.assertEqual(set(restored.positions), {"AAAIRT"})
        self.assertEqual(len(restored.orders), len(broker.orders))

if __name__ == "__main__":
    unittest.main()
