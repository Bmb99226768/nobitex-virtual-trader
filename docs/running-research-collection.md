# Running the manual Nobitex research collection

A manual-only GitHub Actions workflow is available at
`.github/workflows/collect-historical-research-sample.yml`. It has no cron,
requires no API key or account credentials, and calls only public Nobitex
market-data endpoints. It never submits orders.

## What it does

1. Reads the current public IRT market list. The public adapter enforces the
   strict 1,000–500,000 Toman price filter; suspended markets are excluded.
2. Selects up to 15 eligible markets with the highest quoted Toman volume.
3. Measures behavior from up to 500 closed 5m candles per candidate.
4. Selects disjoint high-volatility, directional-ranking and quiet/range groups.
   These are relative rankings in the candidate pool, not absolute guarantees
   that a selected market meets a minimum trend or volatility threshold.
5. Requests up to 3,000 5m, 500 1h and 500 4h candles for each selected market.
6. Saves normalized OHLCV, selection metrics, gaps, completeness flags,
   per-page pagination diagnostics and per-symbol errors in a JSON artifact.

## Interpreting history coverage

Each timeframe records requested and received candle counts, page count,
missing intervals, per-page raw/eligible/unique counts, and a termination
reason. If the public API returns an empty page before the requested count is
reached, the dataset remains incomplete and the reason is recorded as
`api_returned_empty_page`. This indicates that the API supplied no more rows
for that query; it does not by itself prove why (for example, listing age,
endpoint retention, or API-side query behavior). No candles are fabricated.

A bundle is complete only when all three resolutions reach their requested
counts without gaps and have an overlapping time range.

## Running it

The workflow is manual only. It is not scheduled and does not change the
paper-trader workflow. Download the artifact
`nobitex-historical-research-sample` after a successful run.

## Important limits

- Nobitex UDF history coverage and rate limits may vary. Requests are
  sequential with a configurable delay; failed symbols are recorded.
- Historical order-book depth is not included. Order-book-dependent explosive
  confirmations and depth-based fills are not validated by this dataset.
- Fees, slippage, multi-position capital allocation and trailing exits still
  need explicit modeling before portfolio performance claims.

## Optional durable D1 history archive

The collector can also append the downloaded closed candles to the private
Cloudflare D1 database through the authenticated Worker endpoint
`/internal/history`. The archive is append-only and keyed by
`(symbol, resolution, timestamp)`; rerunning a collection is idempotent.
A conflicting candle for an existing key aborts the write rather than
silently replacing historical data. Each request contains at most 500 rows.

This feature is deliberately optional until the private Cloudflare resources
are provisioned. To enable it, first apply migration
`migrations/0004_historical_candles.sql`, configure the Worker D1 binding
`DB`, deploy the Worker, and set a strong `INTERNAL_API_TOKEN` secret.
Then add GitHub Actions repository secrets:
- `CLOUDFLARE_HISTORY_URL`: the deployed Worker base URL (HTTPS).
- `CLOUDFLARE_HISTORY_TOKEN`: the same token configured in the Worker.

If both secrets are absent, the manual workflow continues to produce its
downloadable research artifact and reports that durable archival is disabled.
If only one is present, collection stops rather than pretending archival
succeeded. If archival is enabled and a write fails, the workflow fails.
No scheduled collection is enabled by this change.

The archive stores only public market OHLCV data. It does not store account
credentials, balances, private Nobitex data, or real orders. The first run
archives the history currently returned by the API; later runs append newly
available candles while retaining earlier rows. This accumulates history
forward in time, but cannot recover older candles that the public API never
returns. Completeness and gaps must still be checked before backtesting.
