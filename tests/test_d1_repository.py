import asyncio
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path

from storage.d1_repository import D1PaperRepository, D1RepositoryError
from virtual_trader.paper_broker import PaperBroker


ROOT = Path(__file__).resolve().parents[1]


class FakeStatement:
    def __init__(self, database, sql):
        self.database = database
        self.sql = sql
        self.params = ()

    def bind(self, *params):
        self.params = params
        return self

    async def first(self):
        cursor = self.database.connection.execute(self.sql, self.params)
        row = cursor.fetchone()
        return dict(row) if row is not None else None

    async def all(self):
        cursor = self.database.connection.execute(self.sql, self.params)
        return {"results": [dict(row) for row in cursor.fetchall()]}

    async def run(self):
        cursor = self.database.connection.execute(self.sql, self.params)
        return {"success": True, "meta": {"changes": cursor.rowcount}}


class FakeD1:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        for migration in ("0001_init.sql", "0002_paper_broker_persistence.sql", "0003_scan_cursor.sql", "0004_historical_candles.sql", "0005_position_recovery_metadata.sql", "0006_closed_trade_strategy.sql"):
            sql = (ROOT / "migrations" / migration).read_text(encoding="utf-8")
            self.connection.executescript(sql)

    def prepare(self, sql):
        return FakeStatement(self, sql)

    async def batch(self, statements):
        try:
            self.connection.execute("BEGIN")
            results = []
            for statement in statements:
                cursor = self.connection.execute(statement.sql, statement.params)
                results.append({
                    "success": True,
                    "meta": {"changes": cursor.rowcount},
                    "results": [dict(row) for row in cursor.fetchall()] if cursor.description else [],
                })
            self.connection.commit()
            return results
        except Exception:
            self.connection.rollback()
            raise


def book():
    return {
        "bids": [[100, 1000], [99, 1000]],
        "asks": [[101, 1000], [102, 1000]],
    }


class D1PaperRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeD1()

    def test_initializes_and_restores_portfolio_across_repository_instances(self):
        async def run():
            first = D1PaperRepository(self.db)
            broker = await first.load()
            self.assertEqual(first.version, 0)
            self.assertEqual(broker.cash, Decimal("5000000"))
            broker.submit_market_buy(
                "ABCIRT", book(), budget_toman=100000,
                fee_rate=0.001, timestamp=100,
            )
            version = await first.save(broker, timestamp=101, event_type="test_buy")
            self.assertEqual(version, 1)

            second = D1PaperRepository(self.db)
            restored = await second.load()
            self.assertEqual(second.version, 1)
            self.assertEqual(restored.cash, broker.cash)
            self.assertEqual(restored.positions["ABCIRT"].quantity,
                             broker.positions["ABCIRT"].quantity)
            self.assertEqual(len(restored.orders), 1)
            self.assertEqual(len(restored.fills), len(broker.fills))
            self.assertEqual(restored._sequence, broker._sequence)
        asyncio.run(run())

    def test_persists_partial_exit_stop_flags_and_single_completed_trade(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            broker.submit_market_buy(
                "ABCIRT", book(), budget_toman=100000,
                fee_rate=0, timestamp=200,
            )
            position = broker.positions["ABCIRT"]
            position.strategy = "explosive"
            position.stop_price = Decimal("95")
            position.high_watermark = Decimal("120")
            position.trailing_active = True
            initial_qty = position.quantity
            sell_book = {
                "bids": [[102, 1000], [101, 1000]],
                "asks": [[103, 1000], [104, 1000]],
            }
            broker.submit_market_sell(
                "ABCIRT", sell_book, quantity=initial_qty / 2,
                fee_rate=0, timestamp=201,
            )
            remaining = broker.positions["ABCIRT"]
            remaining.explosive_partial_taken = True
            remaining.stop_exit_triggered = True
            await repo.save(broker, timestamp=202)

            reloaded_repo = D1PaperRepository(self.db)
            restored = await reloaded_repo.load()
            pos = restored.positions["ABCIRT"]
            self.assertTrue(pos.trailing_active)
            self.assertTrue(pos.explosive_partial_taken)
            self.assertTrue(pos.stop_exit_triggered)
            self.assertEqual(pos.stop_price, Decimal("95"))
            self.assertEqual(pos.partial_exit_count, 1)
            self.assertGreater(pos.realized_pnl_accumulated, 0)

            restored.submit_market_sell(
                "ABCIRT", sell_book, quantity=restored.positions["ABCIRT"].quantity,
                fee_rate=0, timestamp=203,
            )
            await reloaded_repo.save(restored, timestamp=204)
            final_repo = D1PaperRepository(self.db)
            final = await final_repo.load()
            self.assertEqual(len(final.closed_trades), 1)
            self.assertEqual(final.closed_trades[0]["partial_exit_count"], 1)
            self.assertEqual(final.closed_trades[0]["strategy"], "explosive")
            self.assertEqual(final.closed_trades[0]["opened_at"], 200)
            self.assertEqual(Decimal(final.closed_trades[0]["quantity"]), initial_qty)
            self.assertNotIn("ABCIRT", final.positions)
        asyncio.run(run())

    def test_stale_writer_rolls_back_every_change(self):
        async def run():
            repo_a = D1PaperRepository(self.db)
            repo_b = D1PaperRepository(self.db)
            broker_a = await repo_a.load()
            broker_b = await repo_b.load()

            broker_a.cash -= Decimal("100")
            await repo_a.save(broker_a, timestamp=300)

            broker_b.cash -= Decimal("500")
            with self.assertRaises(D1RepositoryError):
                await repo_b.save(broker_b, timestamp=301)

            verifier = D1PaperRepository(self.db)
            current = await verifier.load()
            self.assertEqual(current.cash, Decimal("4999900"))
            self.assertEqual(verifier.version, 1)
            events = await self.db.prepare(
                "SELECT COUNT(*) AS count FROM runtime_events"
            ).first()
            self.assertEqual(events["count"], 1)
        asyncio.run(run())

    def test_repeated_saves_do_not_duplicate_fill_or_trade_ledger_rows(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            broker.submit_market_buy(
                "ABCIRT", book(), budget_toman=100000,
                fee_rate=0, timestamp=400,
            )
            await repo.save(broker, timestamp=401)
            await repo.save(broker, timestamp=402)
            counts = await self.db.prepare(
                "SELECT (SELECT COUNT(*) FROM fills) AS fills, "
                "(SELECT COUNT(*) FROM orders) AS orders"
            ).first()
            self.assertEqual(counts["fills"], len(broker.fills))
            self.assertEqual(counts["orders"], len(broker.orders))
        asyncio.run(run())

    def test_position_strategy_and_original_stop_survive_repository_restart(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            broker.submit_market_buy(
                "ABCIRT", book(), budget_toman=100000,
                fee_rate=0, timestamp=450,
            )
            position = broker.positions["ABCIRT"]
            position.strategy = "explosive"
            position.initial_stop_price = Decimal("95")
            position.stop_price = Decimal("112")
            await repo.save(broker, timestamp=451)

            restored_repo = D1PaperRepository(self.db)
            restored = await restored_repo.load()
            recovered = restored.positions["ABCIRT"]
            self.assertEqual(recovered.strategy, "explosive")
            self.assertEqual(recovered.initial_stop_price, Decimal("95"))
            self.assertEqual(recovered.stop_price, Decimal("112"))
        asyncio.run(run())


    def test_closed_trade_engine_and_open_time_survive_repository_restart(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            broker.submit_market_buy(
                "WAVEIRT", book(), budget_toman=100000,
                fee_rate=0, timestamp=700,
            )
            broker.positions["WAVEIRT"].strategy = "explosive"
            sell_book = {
                "bids": [[102, 1000], [101, 1000]],
                "asks": [[103, 1000], [104, 1000]],
            }
            broker.submit_market_sell(
                "WAVEIRT", sell_book,
                quantity=broker.positions["WAVEIRT"].quantity,
                fee_rate=0, timestamp=701,
            )
            await repo.save(broker, timestamp=702)
            restored_repo = D1PaperRepository(self.db)
            restored = await restored_repo.load()
            trade = restored.closed_trades[0]
            self.assertEqual(trade["strategy"], "explosive")
            self.assertEqual(trade["opened_at"], 700)
            self.assertGreater(Decimal(trade["average_entry_price"]), Decimal("0"))
            await restored_repo.save(restored, timestamp=703)
            count = await self.db.prepare("SELECT COUNT(*) AS count FROM closed_trades").first()
            self.assertEqual(count["count"], 1)
        asyncio.run(run())

    def test_wave_alert_state_survives_repository_restart(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            states = await repo.load_wave_states()
            states["PONSIRT"] = {
                "active": True, "start_price": 12500,
                "start_time": 1796900000, "last_stage": "wave_start",
            }
            await repo.save(
                broker, timestamp=1796900001, wave_states=states,
                event_type="wave_state_update",
            )
            next_repo = D1PaperRepository(self.db)
            await next_repo.load()
            restored_states = await next_repo.load_wave_states()
            self.assertEqual(restored_states["PONSIRT"]["start_price"], 12500)
            self.assertTrue(restored_states["PONSIRT"]["active"])
        asyncio.run(run())

    def test_scan_cursor_survives_restart_and_rejects_non_toman_symbols(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            self.assertIsNone(await repo.load_scan_cursor())
            await repo.save(
                broker, timestamp=500, last_scanned_symbol="PONSIRT"
            )
            next_repo = D1PaperRepository(self.db)
            await next_repo.load()
            self.assertEqual(await next_repo.load_scan_cursor(), "PONSIRT")
            with self.assertRaises(D1RepositoryError):
                await next_repo.save(
                    await next_repo.load(), timestamp=501,
                    last_scanned_symbol="PONSUSDT",
                )
        asyncio.run(run())


    def test_legacy_closed_trade_key_survives_new_attribution_columns_without_duplicate(self):
        async def run():
            repo = D1PaperRepository(self.db)
            broker = await repo.load()
            broker.submit_market_buy(
                "OLDIRT", book(), budget_toman=100000,
                fee_rate=0, timestamp=800,
            )
            broker.submit_market_sell(
                "OLDIRT", {
                    "bids": [[102, 1000], [101, 1000]],
                    "asks": [[103, 1000], [104, 1000]],
                },
                quantity=broker.positions["OLDIRT"].quantity,
                fee_rate=0, timestamp=801,
            )
            await repo.save(broker, timestamp=802)
            await self.db.prepare(
                "UPDATE closed_trades SET trade_key = ?, strategy = ?, "
                "opened_at = NULL, average_entry_price_toman = ?"
            ).bind("legacy-key-from-old-schema", "legacy", "0").run()
            self.db.connection.commit()
            restored_repo = D1PaperRepository(self.db)
            restored = await restored_repo.load()
            await restored_repo.save(restored, timestamp=803)
            count = await self.db.prepare(
                "SELECT COUNT(*) AS count FROM closed_trades"
            ).first()
            self.assertEqual(count["count"], 1)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
