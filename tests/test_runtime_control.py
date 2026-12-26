import asyncio
import json
import unittest

from runtime import control_state


class FakeStatement:
    def __init__(self, database, sql):
        self.database = database
        self.sql = sql
        self.params = ()

    def bind(self, *params):
        self.params = params
        return self

    async def first(self):
        self.database.read_count += 1
        await asyncio.sleep(0)
        return {"payload_json": json.dumps({"paused": self.database.paused})}

    async def run(self):
        self.database.paused = json.loads(self.params[0])["paused"]
        return {"success": True}


class FakeDatabase:
    def __init__(self, paused=False):
        self.paused = paused
        self.read_count = 0

    def prepare(self, sql):
        return FakeStatement(self, sql)


class RuntimePauseCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        control_state._invalidate_pause_cache()
        control_state._pause_read_task = None
        control_state._pause_read_task_generation = None

    async def test_repeated_reads_use_short_lived_cache(self):
        database = FakeDatabase(paused=False)

        first = await control_state.read_trader_paused(database)
        second = await control_state.read_trader_paused(database)

        self.assertFalse(first)
        self.assertFalse(second)
        self.assertEqual(database.read_count, 1)

    async def test_concurrent_reads_share_one_d1_query(self):
        database = FakeDatabase(paused=True)

        results = await asyncio.gather(*[
            control_state.read_trader_paused(database) for _ in range(8)
        ])

        self.assertEqual(results, [True] * 8)
        self.assertEqual(database.read_count, 1)

    async def test_successful_pause_update_invalidates_cache(self):
        database = FakeDatabase(paused=False)
        self.assertFalse(await control_state.read_trader_paused(database))
        self.assertEqual(database.read_count, 1)

        await control_state.set_trader_paused(database, True)
        self.assertTrue(await control_state.read_trader_paused(database))
        self.assertEqual(database.read_count, 2)

    async def test_post_invalidation_read_does_not_join_old_inflight_query(self):
        class SlowFirstReadDatabase(FakeDatabase):
            def __init__(self):
                super().__init__(paused=False)
                self.first_read_started = asyncio.Event()
                self.release_first_read = asyncio.Event()

            def prepare(self, sql):
                database = self

                class Statement(FakeStatement):
                    async def first(self):
                        database.read_count += 1
                        snapshot = database.paused
                        if database.read_count == 1:
                            database.first_read_started.set()
                            await database.release_first_read.wait()
                        return {"payload_json": json.dumps({"paused": snapshot})}

                return Statement(database, sql)

        database = SlowFirstReadDatabase()
        old_read = asyncio.create_task(control_state.read_trader_paused(database))
        await database.first_read_started.wait()

        await control_state.set_trader_paused(database, True)
        fresh_read = await control_state.read_trader_paused(database)

        self.assertTrue(fresh_read)
        self.assertEqual(database.read_count, 2)

        database.release_first_read.set()
        self.assertFalse(await old_read)
        self.assertTrue(await control_state.read_trader_paused(database))
        self.assertEqual(database.read_count, 2)

    async def test_failed_write_does_not_report_success(self):
        class FailingDatabase:
            def prepare(self, sql):
                raise RuntimeError("D1 unavailable")

        with self.assertRaises(control_state.RuntimeControlError):
            await control_state.set_trader_paused(FailingDatabase(), True)


if __name__ == "__main__":
    unittest.main()
