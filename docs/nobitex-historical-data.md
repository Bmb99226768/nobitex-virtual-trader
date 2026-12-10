# Nobitex historical OHLCV collection

## What is implemented

`market_data/nobitex_public.py` now accepts an explicit `to_timestamp` on
`get_candles`, while retaining the existing 1–500 countback bound. This lets
research code request older pages without changing the live clock.

`research/nobitex_history.py` adds a transport-independent collector:

- Supports only Nobitex IRT symbols and the resolutions exposed by the public UDF endpoint.
- Requests pages of at most 500 candles and moves the next `to` cutoff to one
  second before the oldest timestamp received.
- Keeps only closed candles, validates finite OHLCV values and OHLC relationships,
  sorts chronologically, and deduplicates exact overlaps.
- Rejects conflicting duplicate timestamps and refuses to fabricate missing bars.
- Reports missing intervals and marks the dataset complete only when the requested
  count was obtained without gaps.

Example:

```python
import time
from market_data.nobitex_public import NobitexPublicMarketData
from research.nobitex_history import download_history

client = NobitexPublicMarketData()
dataset = download_history(
    "ABCIRT",
    "5",
    2_000,
    fetch_page=lambda symbol, resolution, count, to:
        client.get_candles(symbol, resolution, count, to_timestamp=to),
    page_size=500,
    end_timestamp=int(time.time()),
)
if not dataset.complete:
    raise RuntimeError(
        f"Historical data incomplete: {dataset.missing_intervals}"
    )
```

## API behavior and caveats

Nobitex documents `GET /market/udf/history` with `symbol`, `resolution`,
`to`, optional `from`, `countback`, and `page`; the documentation states
that no more than 500 bars are returned per request. The collector uses
countback plus a decreasing `to` cutoff rather than relying on undocumented
assumptions about page-number overlap. The `to` timestamp follows the UDF
right-edge convention and is treated as an exclusive boundary.

References:
- [Official Nobitex API documentation — OHLC history](https://github.com/nobitex/docs-api/blob/master/source/includes/_market_data.md)
- [TradingView UDF history request semantics](https://www.tradingview.com/charting-library-docs/latest/connecting_data/UDF/)

The code and unit tests validate local pagination behavior, but a live multi-page
smoke test against Nobitex is still required before trusting a downloaded dataset.
Historical coverage may differ by symbol and resolution. A request returning
fewer than the requested bars is not automatically an API bug; the collector
reports the shortfall.

## Dataset acceptance checklist

Before a dataset is used in strategy evaluation:

1. Confirm `symbol` ends in `IRT`; UDF OHLC prices are already Toman.
2. Confirm resolution and timestamp spacing; do not interpolate missing candles.
3. Exclude the currently open candle.
4. Review the missing-interval report and compare counts against the requested range.
5. Persist the raw response or normalized dataset with retrieval time, symbol,
   resolution, and source endpoint so the exact test input is reproducible.
6. Keep development/calibration dates separate from the untouched out-of-sample period.

## Order-book limitation

The historical OHLCV endpoint does not provide historical bid/ask depth snapshots.
Current order-book snapshots must never be attached to old candles. The explosive
engine's imbalance/spread confirmations and any fill model that depends on
historical depth must remain disabled in OHLCV-only backtests unless a genuine,
timestamped historical order-book dataset is supplied. OHLCV-only results must be
labelled as such and cannot validate order-book-dependent entries or fills.
