-- D1 persistence adapter support for the paper broker.
-- Apply after 0001_init.sql. This migration adds fields needed to restore
-- the complete in-memory PaperBroker without losing partial-exit/stop state.

ALTER TABLE portfolio ADD COLUMN broker_sequence INTEGER NOT NULL DEFAULT 0;

ALTER TABLE positions ADD COLUMN trailing_active INTEGER NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN explosive_partial_taken INTEGER NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN trade_quantity TEXT NOT NULL DEFAULT '0';
ALTER TABLE positions ADD COLUMN trade_entry_cost_toman TEXT NOT NULL DEFAULT '0';
ALTER TABLE positions ADD COLUMN realized_pnl_accumulated_toman TEXT NOT NULL DEFAULT '0';
ALTER TABLE positions ADD COLUMN gross_exit_accumulated_toman TEXT NOT NULL DEFAULT '0';
ALTER TABLE positions ADD COLUMN net_exit_accumulated_toman TEXT NOT NULL DEFAULT '0';
ALTER TABLE positions ADD COLUMN exit_fees_accumulated_toman TEXT NOT NULL DEFAULT '0';
ALTER TABLE positions ADD COLUMN partial_exit_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN stop_exit_triggered INTEGER NOT NULL DEFAULT 0;

ALTER TABLE fills ADD COLUMN fill_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_fills_fill_key ON fills(fill_key);

ALTER TABLE closed_trades ADD COLUMN exit_fees_toman TEXT NOT NULL DEFAULT '0';
ALTER TABLE closed_trades ADD COLUMN partial_exit_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE closed_trades ADD COLUMN trade_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_closed_trades_trade_key ON closed_trades(trade_key);

-- A failed optimistic-version check violates this constraint and rolls back
-- the entire D1 batch, including all portfolio/ledger writes.
CREATE TABLE IF NOT EXISTS write_guard (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  guard_value INTEGER NOT NULL CHECK (guard_value = 1)
);
