# Scan-cycle integration

The first runtime orchestration layer is `runtime/scan_cycle.py`.

- Reads the eligible Nobitex RLS/IRT market universe using the public stats endpoint.
- Uses the persisted rotation cursor and prioritizes currently open paper positions.
- Fetches closed 5m, 1h and 4h candles plus a fresh order book for each selected market.
- Calls the existing multi-timeframe, fast-momentum, explosive-momentum and ordinary opportunity engines.
- Advances stateful early-wave classifications and returns alert messages separately.
- Returns updated wave state and cursor so the caller can persist them with the paper portfolio.
- Never submits a real order and currently executes zero paper orders.

## Deliberate safety boundary

This module does not yet mutate the paper broker. The broker's fee/slippage assumptions,
position sizing limits and stop parameters still need historical calibration and explicit
configuration. It is safer to produce analysis and alerts than to silently execute virtual
entries with unapproved risk assumptions.

## Scan coverage

The default batch size is 8 markets per cycle. This prioritizes open positions and fairly
rotates the rest of the eligible universe. It does not claim that every market is analyzed
every five minutes; full-universe coverage depends on the number of eligible markets,
the configured batch size and Nobitex API latency/rate limits. The request delay is
configurable and defaults conservatively to 0.75 seconds between calls.
