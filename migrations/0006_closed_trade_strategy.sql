-- Preserve strategy attribution after a paper position is fully closed.
-- Existing rows remain explicitly legacy because their engine cannot be inferred.
ALTER TABLE closed_trades ADD COLUMN strategy TEXT NOT NULL DEFAULT 'legacy';
