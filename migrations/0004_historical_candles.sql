-- Append-only archive for closed Nobitex public OHLCV candles.
-- Keys are stable across collection runs; repeated candles are idempotent.
CREATE TABLE IF NOT EXISTS historical_candles (
  symbol TEXT NOT NULL CHECK (symbol GLOB '*IRT' AND symbol NOT GLOB '*[^A-Z0-9IRT]*'),
  resolution TEXT NOT NULL CHECK (resolution IN ('5','15','60','240')),
  timestamp INTEGER NOT NULL CHECK (timestamp > 0),
  open_toman TEXT NOT NULL,
  high_toman TEXT NOT NULL,
  low_toman TEXT NOT NULL,
  close_toman TEXT NOT NULL,
  volume TEXT NOT NULL,
  inserted_at INTEGER NOT NULL,
  PRIMARY KEY (symbol, resolution, timestamp)
);

CREATE INDEX IF NOT EXISTS idx_history_symbol_resolution_time
ON historical_candles(symbol, resolution, timestamp);

CREATE TRIGGER IF NOT EXISTS historical_candles_immutable_conflict
BEFORE INSERT ON historical_candles
WHEN EXISTS (
  SELECT 1 FROM historical_candles old
  WHERE old.symbol = NEW.symbol
    AND old.resolution = NEW.resolution
    AND old.timestamp = NEW.timestamp
    AND (
      old.open_toman != NEW.open_toman OR
      old.high_toman != NEW.high_toman OR
      old.low_toman != NEW.low_toman OR
      old.close_toman != NEW.close_toman OR
      old.volume != NEW.volume
    )
)
BEGIN
  SELECT RAISE(ABORT, 'conflicting historical candle');
END;
