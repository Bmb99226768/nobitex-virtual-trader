-- Preserve strategy-specific supervision and the original risk anchor across restarts.
ALTER TABLE positions ADD COLUMN initial_stop_price_toman TEXT;
ALTER TABLE positions ADD COLUMN strategy TEXT NOT NULL DEFAULT 'ordinary';
