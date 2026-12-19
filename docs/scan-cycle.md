# Scan-cycle integration

`runtime/scan_cycle.py` performs read-only market analysis. The GitHub Actions runner
then passes its results to the paper broker for simulated entries, exits and persistence.

- Reads the live eligible Nobitex IRT market universe. The market adapter enforces the
  strict price range: greater than 1,000 and less than 500,000 toman.
- The production runner enables full-universe mode: it scans every eligible market
  returned by Nobitex, even if the configured batch-size value is lower than the
  current market count. Open positions are prioritized first.
- Fetches closed 5m, 1h and 4h candles plus a fresh order book for each selected market.
- Calls the multi-timeframe, fast-momentum, explosive-momentum and ordinary opportunity
  engines. Explosive entries are an independent paper-entry path after the dedicated
  confirmation and shared risk/liquidity checks.
- Advances stateful early-wave classifications and returns alert messages separately.
- The runner executes only simulated orders, then commits the portfolio and alert state
  through the authenticated Cloudflare D1 bridge before sending trade-fill notifications.

## Safety boundary

The scanner reads public market data only. It has no real Nobitex order endpoint or
trading credentials. Paper orders are simulated against public order-book depth and
include configured fees and slippage; simulated fills are not guaranteed real fills.

## Timing and coverage

The Worker configuration currently declares a 15-minute cron that dispatches the
GitHub Actions workflow. Each production cycle is configured for full eligible-market
coverage, not a rotating subset. The actual number scanned, per-market failures and
elapsed time are reported in the cycle summary. The workflow timeout and Nobitex API
rate limits still need observation under a live cycle.
