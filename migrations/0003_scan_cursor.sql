-- Persistent cursor for fair, rotating coverage of the RLS market universe.
CREATE TABLE IF NOT EXISTS scan_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  last_scanned_symbol TEXT,
  updated_at INTEGER NOT NULL
);
