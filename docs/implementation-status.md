# Implementation status — virtual trader

This document distinguishes implemented code from live-runtime integration.

## Implemented on `feature/analysis-engine-port`

- Public Nobitex RLS market-data adapter: market stats, UDF candles and order book; prices normalized to toman and symbols restricted to IRT.
- Cloudflare async Fetch adapter for public market data.
- Ported scanner intraday indicators and market-structure analysis.
- Multi-timeframe analysis service for 5m, derived complete 15m, 1h and 4h.
- Closed-hour 24h/48h/72h/96h cumulative return measurements with start/end time and price.
- Fast early-momentum analysis over contiguous closed 5m candles: 5m/10m/15m/30m/60m returns, relative volume, candle close location and acceleration. An early impulse requires a short-window price threshold plus at least one independent corroborating signal; it is not a buy signal.
- Dedicated explosive-momentum engine, separate from ordinary trend scoring: 5m/10m/15m/30m/60m and 2h/3h returns, 60m breakout, volume expansion, top-five order-book bid/ask notional imbalance and spread gate. It marks an already extended 2h/3h move as late rather than chasing it.
- Explosive-position exit evaluator: protects gains after a strong run, can request a 25% partial profit take, and evaluates peak giveback plus multiple short-term reversal signals before recommending full exit. This is a decision module, not yet wired to scheduled position supervision or broker orchestration.
- Stateful wave alerts distinguish early wave start from acceleration after an already extended move (for example, >=12% over 2h or >=10% over 1h), strengthening, weakening, invalidation and entry-candidate events. Caller must persist returned state to suppress repeats across restarts.
- Multi-timeframe opportunity scoring and hard gates for IRT quote, allowed price range, daily extension, spread and analysis readiness.
- Pure risk sizing with fees/slippage and ATR/support initial stop plus monotonic trailing-stop calculations.
- In-memory spot paper broker that consumes order-book depth, models fees, partial fills, cash and positions, and supports snapshot serialization/restoration.
- Position supervision that advances the stop and requests simulated exits using bid depth.
- Persian five-day report formatter.
- Async Bale text sender using Worker Fetch and externally supplied secrets.
- D1 schema migration for portfolio, positions, orders, fills, closed trades, wave states and runtime events.

## Verified

- Public Nobitex API read-only smoke tests previously succeeded for eligible RLS markets, 5m/15m/1h/4h candles and order book.
- GitHub Actions unit suite on this branch: 72 tests passed in the latest verified run (2026-12-10).
- No real order endpoint or account credential exists in the paper broker.
- No changes were made to the previous private or public scanner repositories or to this repository's `main` branch.

## Not complete / not yet verified

- A D1 repository adapter and transactional persistence integration are not yet wired into the Worker. The paper broker is currently in-memory; its snapshot/restore capability is not itself durable storage.
- The full scheduled market-universe scan and concurrency/rate-limit orchestration are not yet connected to the analysis and strategy modules.
- Limit-order lifecycle (resting, expiry, cancellation and conservative queue assumptions) is not yet implemented. Current broker supports order-book market execution and partial fills.
- Position-level aggregation of multiple partial exits into one completed trade needs finalization before performance reporting is treated as authoritative.
- Bale credentials/chat ID are not configured or tested against a real chat.
- Five-day report scheduling is not connected.
- Cron triggers, D1 binding, secrets and Cloudflare Worker runtime deployment are not configured or verified.
- Historical Nobitex-only backtesting/calibration of fast-wave and explosive-momentum thresholds, partial-exit sizing and trailing parameters remains required. These are initial heuristics, not validated against UOMA or a broad sample of rapid movers.
- The risk budget per position and daily loss limit remain configurable/unconfirmed; no unapproved risk percentage is silently assumed.

## Safety boundary

Paper-only. Public/read-only Nobitex market data only. No account access, wallet endpoint or real order placement. Do not enable scheduled execution until durable state, idempotency, recovery and end-to-end tests are complete.
