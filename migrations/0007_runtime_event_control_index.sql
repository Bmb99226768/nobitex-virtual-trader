-- Keep the durable pause-state lookup bounded as runtime_events grows.
-- The control check filters by event_type and reads the newest matching row.
CREATE INDEX IF NOT EXISTS idx_runtime_events_type_id
  ON runtime_events(event_type, id DESC);
