-- Bound duplicate realtime event checks by event type and stream event ID.
-- The JSON expression matches runtime.market_watch_handler._stream_event_already_processed.
CREATE INDEX IF NOT EXISTS idx_runtime_events_stream_event_id
  ON runtime_events(event_type, json_extract(payload_json, '$.stream_event_id'));
