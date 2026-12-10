# Historical replay research harness

`research/backtest.py` provides a deterministic, single-market OHLCV replay
harness. It does not fetch data, connect to accounts, or submit orders.

## No-lookahead contract

- A signal callback receives only candles up to and including the candle that
  has just closed.
- The signal is filled at the following candle's open, never at the signal
  candle's close.
- A signal on the final candle is discarded because no next-open fill exists.
- Entry/exit fees and slippage are explicit required configuration inputs.
- Any position still open at the end is liquidated at the final close with
  configured slippage and fees; this is marked as end-of-data liquidation.
- The harness supports IRT symbols only and reports no real orders submitted.

## Calibration limits

This harness is infrastructure, not evidence that a strategy is profitable.
A useful Nobitex backtest still needs a reliable historical dataset, realistic
fee/slippage assumptions, spread/depth constraints, and a signal callback that
calls the same production analysis logic using only the historical prefix.
Results should be split into development and untouched out-of-sample periods.
Do not tune parameters against the final test period.
