-- Durable Cloudflare D1 schema for the private runtime instance.
-- No credentials or per-user secrets belong in these tables.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS portfolio (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  initial_cash_toman TEXT NOT NULL,
  cash_toman TEXT NOT NULL,
  max_open_positions INTEGER NOT NULL CHECK (max_open_positions BETWEEN 1 AND 3),
  version INTEGER NOT NULL DEFAULT 1,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
  symbol TEXT PRIMARY KEY,
  quantity TEXT NOT NULL,
  average_entry_price_toman TEXT NOT NULL,
  total_entry_cost_toman TEXT NOT NULL,
  opened_at INTEGER NOT NULL,
  stop_price_toman TEXT,
  high_watermark_toman TEXT,
  status TEXT NOT NULL CHECK (status IN ('open','closing')),
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL CHECK (side IN ('buy','sell')),
  order_type TEXT NOT NULL CHECK (order_type IN ('market','limit')),
  limit_price_toman TEXT,
  requested_quantity TEXT NOT NULL,
  filled_quantity TEXT NOT NULL DEFAULT '0',
  average_fill_price_toman TEXT NOT NULL DEFAULT '0',
  fees_toman TEXT NOT NULL DEFAULT '0',
  status TEXT NOT NULL CHECK (status IN ('pending','partially_filled','filled','cancelled','expired','rejected')),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fills (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id TEXT NOT NULL REFERENCES orders(id),
  symbol TEXT NOT NULL,
  side TEXT NOT NULL CHECK (side IN ('buy','sell')),
  quantity TEXT NOT NULL,
  price_toman TEXT NOT NULL,
  notional_toman TEXT NOT NULL,
  fee_toman TEXT NOT NULL,
  slippage_percent TEXT,
  timestamp INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS closed_trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  symbol TEXT NOT NULL,
  quantity TEXT NOT NULL,
  gross_proceeds_toman TEXT NOT NULL,
  net_proceeds_toman TEXT NOT NULL,
  allocated_entry_cost_toman TEXT NOT NULL,
  realized_pnl_toman TEXT NOT NULL,
  opened_at INTEGER,
  closed_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS wave_states (
  symbol TEXT PRIMARY KEY,
  state_json TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_type TEXT NOT NULL,
  symbol TEXT,
  payload_json TEXT NOT NULL,
  created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_status_created ON orders(status, created_at);
CREATE INDEX IF NOT EXISTS idx_fills_symbol_time ON fills(symbol, timestamp);
CREATE INDEX IF NOT EXISTS idx_trades_closed_at ON closed_trades(closed_at);
CREATE INDEX IF NOT EXISTS idx_events_created ON runtime_events(created_at);
