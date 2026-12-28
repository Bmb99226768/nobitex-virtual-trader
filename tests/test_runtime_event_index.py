import sqlite3
import unittest
from pathlib import Path


class RuntimeEventIndexTests(unittest.TestCase):
    def test_stream_event_lookup_uses_expression_index(self):
        connection = sqlite3.connect(":memory:")
        connection.execute(
            "CREATE TABLE runtime_events (id INTEGER PRIMARY KEY, event_type TEXT, payload_json TEXT)"
        )
        migration = Path(__file__).resolve().parents[1] / "migrations" / "0008_runtime_event_stream_id_index.sql"
        connection.executescript(migration.read_text(encoding="utf-8"))
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM runtime_events "
            "WHERE event_type IN ('realtime_market_watch','realtime_position_watch') "
            "AND json_extract(payload_json, '$.stream_event_id') = ? LIMIT 1",
            ("probe-event",),
        ).fetchall()
        plan_text = " ".join(str(row) for row in plan)
        self.assertIn("idx_runtime_events_stream_event_id", plan_text)


if __name__ == "__main__":
    unittest.main()
