# Production strategy adapter for historical replay

`research/strategy_adapter.py` connects the existing multi-timeframe analysis
service to the generic single-symbol replay engine.

## Time alignment and lookahead protection

The replay callback is invoked after each 5-minute candle closes. For a
five-minute candle with start timestamp (t), the decision boundary is
(t + 300) seconds. A 1-hour candle is visible only if
`hourly.time + 3600 <= decision_boundary`; a 4-hour candle is visible only if
`four_hour.time + 14400 <= decision_boundary`. The current 5-minute candle
must itself be closed. This prevents an unfinished higher-timeframe candle
from leaking its eventual close/high/low/volume into the earlier decision.

The adapter calls `analyze_market_snapshot` with the as-of 5m/1h/4h candles.
The analysis service derives 15m candles only from complete 5m buckets. The
adapter emits a replay buy intent only when the production setup reports
`buy_confirmed`; the replay engine fills it at the next 5m open.

## Deliberate limits

- No historical order-book dataset is supplied. The adapter passes no book and
  explicitly marks explosive entry as not evaluated. It does not pretend a
  current order book represents a historical one.
- Spread/depth gates and order-book fill quality are not validated by these
  OHLCV-only results.
- The adapter does not invent sell signals. It maps only explicit sell/exit
  stages if the analysis service emits them; otherwise it holds. Position
  manager/trailing-stop integration is a separate next step.
- Single-symbol replay is not the final multi-symbol portfolio simulation.
- Fee and slippage assumptions remain mandatory explicit backtest inputs.
- The adapter's unit tests verify timestamp cutoffs and intent mapping. A
  full strategy run still requires a verified historical dataset with enough
  contiguous candles in all required timeframes.

This is research plumbing, not evidence that the strategy is profitable.
