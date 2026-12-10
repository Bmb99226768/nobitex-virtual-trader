# Running the manual Nobitex research collection

A manual-only GitHub Actions workflow is available at
`.github/workflows/collect-historical-research-sample.yml`. It has no cron,
requires no API key or account credentials, and calls only public Nobitex
market-data endpoints. It never submits orders.

## What it does

1. Reads the current public IRT market list. The public adapter already enforces
   the strict 1,000–500,000 Toman price filter; suspended markets are excluded.
2. Selects up to 15 eligible markets with the highest quoted Toman volume as a
   liquidity-oriented candidate pool.
3. Fetches up to 500 closed 5m candles for each candidate and measures realized
   daily volatility, net return and directional efficiency.
4. Selects disjoint groups based on measured behavior: high volatility,
   directional trend and quiet/range-like. The grouping is not based on coin
   names or a single-day percentage change.
5. Downloads up to 3,000 5m, 500 1h and 500 4h candles for each selected market.
6. Saves normalized OHLCV data, selection metrics, gaps, completeness flags and
   per-symbol errors in a JSON artifact retained for seven days.

The initial 15-market candidate pool is a liquidity screen, not a claim that
these are the best trading opportunities. The final groups include a quiet
control group; failed breakouts and false starts remain in the data.

## Running it

In the repository, switch to branch `feature/analysis-engine-port`, open
**Actions**, select **Collect Nobitex Historical Research Sample**, choose
**Run workflow**, keep the conservative defaults, and start the run. When it
finishes, download the artifact named
`nobitex-historical-research-sample`.

The workflow is manual only. It is not scheduled and does not change the
production paper-trader workflow.

## Important limits

- Nobitex UDF rate limits and historical coverage may vary. Requests are
  sequential with a configurable delay; failed symbols are recorded rather
  than silently skipped.
- A bundle is complete only when all three resolutions reach their requested
  counts without gaps and have an overlapping time range.
- The artifact is research data, not a buy list or a performance report.
- Historical order-book depth is not included. Order-book-dependent explosive
  confirmations and depth-based fills are not validated by this dataset.
- Fees, slippage, multi-position capital allocation and trailing exits still
  need to be modeled explicitly before portfolio performance claims.
