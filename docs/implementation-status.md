# Implementation status — virtual trader

This document distinguishes implemented code from live-runtime integration.

## Implemented on `feature/analysis-engine-port`

- Historical research replay harness: `research/backtest.py` evaluates signals on each closed candle and fills only at the next candle open; fee and slippage assumptions are mandatory inputs. It reports net PnL, win rate, profit factor, expectancy, close-based drawdown and fees. `research/strategy_adapter.py` now connects the production multi-timeframe analysis service to replay and exposes only higher-timeframe candles fully closed at each 5m decision boundary. It maps only explicit `buy_confirmed` setup stages to replay intents. Historical order-book-dependent explosive entries are explicitly not evaluated. The public market-data client supports an explicit UDF `to` cutoff, and `research/nobitex_history.py` adds bounded pagination, closed-candle filtering, OHLCV validation, deduplication and missing-interval reporting. Live multi-page collection and full strategy replay are not yet verified. `research/multimarket_history.py` now prepares synchronized 5m/1h/4h bundles across a supplied list of IRT symbols, reports per-symbol failures and requires overlapping complete coverage before marking a bundle complete. The research guide defines volatility/trend/range archetypes and requires failed breakouts to be included. `research/sample_selection.py` ranks disjoint behavioral groups using measured 5m realized volatility and directional efficiency. `research/collect_research_sample.py` and the manual-only `.github/workflows/collect-historical-research-sample.yml` collect a public-data artifact without credentials, cron or order submission.

- GitHub Actions runner in `runtime/github_actions_runner.py`: reads the durable paper snapshot from the authenticated Worker bridge, prioritizes open positions, runs a bounded public-data scan, retries failed wave notifications by preserving prior alert state, and commits the cursor/wave state with optimistic versioning. The workflow is manual-dispatch only; no cron is enabled.

- Authenticated GitHub Actions state bridge: Worker-only `GET/POST /internal/state`, Bearer-token protection, D1 version-conflict rejection, and strict IRT/wave-state payload validation. It only transfers virtual portfolio state and exposes no real-trading operation.

- Public Nobitex RLS market-data adapter: market stats, UDF candles and order book; prices normalized to toman and symbols restricted to IRT.
- Cloudflare async Fetch adapter for public market data.
- Ported scanner intraday indicators and market-structure analysis.
- Multi-timeframe analysis service for 5m, derived complete 15m, 1h and 4h.
- Closed-hour 24h/48h/72h/96h cumulative return measurements with start/end time and price.
- Fast early-momentum analysis over contiguous closed 5m candles: 5m/10m/15m/30m/60m returns, relative volume, candle close location and acceleration. An early impulse requires a short-window price threshold plus at least one independent corroborating signal; it is not a buy signal.
- Dedicated explosive-momentum engine, separate from ordinary trend scoring: 5m/10m/15m/30m/60m and 2h/3h returns, 60m breakout, volume expansion, top-five order-book bid/ask notional imbalance and spread gate. It accepts the normalized Nobitex order-book and level dataclasses, and marks an already extended 2h/3h move as late rather than chasing it.
- Explosive opportunity scoring is exposed through the multi-timeframe analysis service. A fresh, corroborated short-window impulse can pass the dedicated gate even when the 24h change is already large; the 2h/3h extension and spread gates still apply. The result remains a candidate, not an authorized order.
- Explosive-position exit decisions are now connected to paper-broker execution: partial profit taking and full exits consume current bid depth. A profit-protection action can only raise the stop; regular position supervision handles stop execution.
- Paper position state persists the explosive partial-exit flag and triggered-stop latch through snapshot/restore. Partial sell fills are accumulated across the life of a position and recorded as one completed trade only when the position is fully closed.
- Stateful wave alerts distinguish early wave start from acceleration after an already extended move (for example, >=12% over 2h or >=10% over 1h), strengthening, weakening, invalidation and entry-candidate events. Caller must persist returned state to suppress repeats across restarts.
- Multi-timeframe opportunity scoring and hard gates for IRT quote, allowed price range, daily extension, spread and analysis readiness.
- Pure risk sizing with fees/slippage and ATR/support initial stop plus a configurable 3.5% minimum initial stop-distance floor, followed by monotonic trailing-stop calculations.
- In-memory spot paper broker that consumes order-book depth, models fees, partial fills, cash and positions, and supports snapshot serialization/restoration.
- Position supervision that advances the stop and requests simulated exits using bid depth.
- Persian five-day report formatter.
- Async Bale text sender using Worker Fetch and externally supplied secrets.
- D1 schema migrations for portfolio, positions, orders, fills, closed trades, wave states, runtime events and a persistent market-rotation cursor.
- Bounded fair-rotation selector prioritizes currently open positions and advances through eligible IRT markets without repeatedly scanning the same leading symbols.
- D1 paper-broker repository adapter: restores the complete broker state and persists portfolio, open positions, strategy identity, original/trailing stop state, stop/explosive flags, orders, fills, completed trades and stateful early-wave alert records. Multi-table saves use D1 atomic batches with an optimistic-version CHECK guard; stale concurrent writers roll back. Orders are upserted only when changed, and fills/trades are deduplicated by stable hashes.
- D1 adapter tests apply both migrations to SQLite and verify restart restoration, partial-exit aggregation, stop-state persistence, wave-alert state recovery, duplicate prevention and stale-writer rollback.

- Bounded scan-cycle orchestration in `runtime/scan_cycle.py`: market-universe fetch, persisted-cursor rotation, open-position priority, sequential 5m/1h/4h candle and order-book reads, ordinary/explosive opportunity analysis, stateful wave classification, per-market failure isolation, and returned persistence payload. `runtime/github_actions_runner.py` connects this cycle to the paper broker, persists the simulated portfolio through the Worker bridge, and reports simulated fills only after a confirmed durable save.

## Verified

- Latest verified full suite: 130 tests passed in run [48536859677](https://github.com/Bmb99226768/nobitex-virtual-trader/actions/runs/48536859677) on 2026-12-10, including measured behavioral sample selection and the read-only collector. A manual-only GitHub Actions workflow is present to fetch a real Nobitex research artifact; it has not yet been run against the live API.

- Unit suite expanded to 97 tests; run [48532283972](https://github.com/Bmb99226768/nobitex-virtual-trader/actions/runs/48532283972) passed on 2026-12-10, including scan-cycle and state-bridge validation tests.

- Public Nobitex API read-only smoke tests previously succeeded for eligible RLS markets, 5m/15m/1h/4h candles and order book.
- GitHub Actions unit suite on this branch: 91 tests passed in run [48530705562](https://github.com/Bmb99226768/nobitex-virtual-trader/actions/runs/48530705562) (2026-12-10), commit `204bbf21db69ba1a22cb2cdbd8c74a0fe97868d8`).
- No real order endpoint or account credential exists in the paper broker.
- The default-branch manual workflow was updated to use the current Cloudflare state secret names; the analysis/runtime implementation remains on `feature/analysis-engine-port`.

- Latest scan-cycle/state-bridge suite: 98 tests passed in run [48532494103](https://github.com/Bmb99226768/nobitex-virtual-trader/actions/runs/48532494103) on 2026-12-10.

## Not complete / not yet verified

- Manual-dispatch runner workflow is present at `.github/workflows/virtual-trader-cycle.yml` on `main`; it checks out `feature/analysis-engine-port` and requires `CLOUDFLARE_STATE_URL` and `CLOUDFLARE_STATE_TOKEN`. The GitHub workflow itself has no schedule trigger; the Worker configuration declares a `*/15 * * * *` cron that dispatches it through the GitHub API. Whether that Worker configuration is currently deployed and successfully dispatching remains to be verified.

- The D1 repository adapter is wired through `runtime/state_bridge.py` into the Worker `/internal/state` routes. `wrangler.jsonc` contains a D1 database ID and `DB` binding, but the existence/accessibility of that remote database and application of migrations `0001`–`0004` have not been verified. Adapter tests use SQLite semantics; a live Cloudflare D1 binding and restart/recovery test remains necessary.
- The bounded market-rotation selector, position-first scan orchestration and D1 cursor are connected in the paper runner. Production runner now enables full-universe mode so the configured batch size cannot truncate the live eligible market list. A real GitHub Actions cycle against the deployed Worker, rate-limit tuning and successful scheduled dispatch remain unverified. The cursor advances only through the contiguous successful prefix of non-priority markets; a failed symbol is not skipped even when later symbols in the same batch succeed.
- Limit-order lifecycle (resting, expiry, cancellation and conservative queue assumptions) is not yet implemented. Current broker supports order-book market execution and partial fills.
- Position-level partial exits are aggregated by the broker and restored through the D1 adapter. A live Cloudflare restart/recovery test is still outstanding.
- Bale credentials/chat ID are not configured or tested against a real chat.
- Five-day report scheduling is not connected.
- A 15-minute cron is declared in `wrangler.jsonc`; live activation is not assumed until the deployed Worker and its dispatch logs are verified. The D1 binding is declared in the same file, but remote database availability, applied migrations, Worker deployment and GitHub/Cloudflare secrets still need end-to-end verification.
- Historical Nobitex-only backtesting/calibration of fast-wave and explosive-momentum thresholds, partial-exit sizing and trailing parameters remains required. These are initial heuristics, not validated against UOMA or a broad sample of rapid movers. The new history collector has unit coverage only; real API pagination, coverage, rate limits and data quality still require a live smoke test. Historical order-book depth is not available in the OHLCV collector, so order-book-dependent explosive signals/fills must not be simulated from current books.
- The risk budget per position and daily loss limit remain configurable/unconfirmed; no unapproved risk percentage is silently assumed.

## Safety boundary

Paper-only. Public/read-only Nobitex market data only. No account access, wallet endpoint or real order placement. The Worker source declares a scheduled dispatch, but production operation must not be considered verified until the deployed Worker, D1 migrations, durable-state recovery, GitHub dispatch and Bale delivery have passed an end-to-end cycle. Keep the system paper-only throughout validation.
