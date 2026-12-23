-- Preserve strategy attribution and full trade identity after a paper position closes.
-- Existing rows remain explicitly legacy because their engine cannot be inferred.
ALTER TABLE closed_trades ADD COLUMN strategy TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE closed_trades ADD COLUMN average_entry_price_toman TEXT NOT NULL DEFAULT '0';
