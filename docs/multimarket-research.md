# Multi-market historical dataset preparation

`research/multimarket_history.py` collects synchronized 5m, 1h and 4h
Nobitex IRT candles for a caller-supplied list of symbols. All three resolutions
use the same fixed `end_timestamp`; each timeframe has its own explicit
`target_counts`. Markets are fetched sequentially, and one symbol's failure
does not discard the others.

Example:

```python
import time
from market_data.nobitex_public import NobitexPublicMarketData
from research.multimarket_history import download_market_sample

client = NobitexPublicMarketData()
sample = download_market_sample(
    ["ABCIRT", "XYZIRT"],
    fetch_page=lambda symbol, resolution, count, to:
        client.get_candles(symbol, resolution, count, to_timestamp=to),
    end_timestamp=int(time.time()),
    target_counts={"5": 500, "60": 500, "240": 500},
)
for symbol, bundle in sample["markets"].items():
    if not bundle.complete:
        print(symbol, "INCOMPLETE", {
            tf: data.missing_intervals
            for tf, data in bundle.timeframes.items()
        })
```

The example symbols are placeholders, not recommendations or confirmed active
Nobitex markets. The collector does not choose markets or infer archetypes.
The production market universe should be sourced from Nobitex public market
statistics, then filtered to the agreed IRT price range before downloading.

## Acceptance rules

- A bundle is complete only if each timeframe reached its requested candle
  count without missing intervals and all three datasets have an overlapping
  time range.
- A common overlap does not imply identical candle timestamps: 5m, 1h and 4h
  bars naturally have different boundaries. The strategy adapter enforces the
  as-of close rule at every 5m decision.
- Missing intervals are reported; they are never filled by interpolation.
- Failed symbols are recorded separately and do not stop the rest of the sample.
- The collector makes only public read requests and submits no orders.

## First research sample

After a real API collection and validation, select several symbols from the
same date window, including:
1. high-volatility / fast-moving markets,
2. sustained directional-trend markets,
3. relatively quiet or range-bound markets.

These labels must be assigned from measured historical behavior, not guessed
from the symbol name or a single recent candle. Do not select only winners:
include failed breakouts and false starts to measure false-positive rates.
Keep the final out-of-sample period untouched during any threshold tuning.

Historical order-book snapshots are not part of this OHLCV bundle. Therefore
the explosive engine's spread/imbalance confirmations remain untested here.
