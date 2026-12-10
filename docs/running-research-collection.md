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
