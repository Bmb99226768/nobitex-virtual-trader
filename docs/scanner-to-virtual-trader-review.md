# Scanner-to-Virtual-Trader Review

Review date: 2026-12-09
Source repository: `Bmb99226768/nobitex-ai-scanner-python` (public, branch `main`)
Target repository: `Bmb99226768/nobitex-virtual-trader` (independent project)

## Scope and safety

This is an inspection and migration-planning document. No files have been copied from or changed in the scanner repository during this review. The private repository `nobitex-ai-trading-bot` is out of scope and must remain unchanged.

The target remains paper-trading only:
- Public/read-only Nobitex market data only.
- No real order endpoints, trading credentials, or real account access.
- Personal portfolio state and notifications must not be stored in this public repository.
- GitHub is source control; Cloudflare Workers is the intended runtime and scheduler.

## Scanner repository inventory

The public scanner currently contains these relevant modules:

| Scanner path | Observed responsibility | Virtual-trader disposition |
|---|---|---|
| `data/market_data.py` | Reads RLS market stats and UDF OHLCV candles; validates responses; filters 1,000 < price < 500,000 toman. | Reimplement/adapt as a read-only market-data adapter. Add a separate public order-book reader; the inspected module does not provide order-book depth. |
| `intraday_engine.py` | Normalizes OHLCV, removes open candles, aggregates 5m candles into complete 15m candles, calculates EMA20/50, RSI14, MACD histogram, ATR14, relative volume and evaluates early setups. | Reuse the validated indicator/analysis concepts and port selected pure functions with dedicated tests. Do not copy scanner orchestration. |
| `trend_engine.py` | Classifies 20-candle market structure (uptrend/downtrend/range/mixed) and includes a standard-library PNG candlestick renderer. | Reuse/adapt trend classification after reviewing thresholds against paper-trading requirements. Chart renderer is optional, not part of the trading core. |
| `quick_monitor.py` | Orchestrates five-minute snapshots, candidate selection, candle requests, multi-timeframe analysis, alert cooldowns and scan metrics. | Do not transplant as-is. Split into Worker-compatible scheduled services and a separate position-monitoring path. |
| `bot_state.py` | Local JSON state with atomic file replacement and backup. | Do not use for durable Cloudflare runtime state. Replace with D1-backed ledger/state and explicit schema/versioning. |
| `market_context.py` | Nobitex market breadth: advancing/declining/unchanged counts and median daily change. | Optional contextual feature only; never a standalone entry/exit signal. |
| `external_market_context.py` | Fear & Greed (Alternative.me) and Bitcoin dominance/global market data (CoinPaprika), with per-provider cache age/staleness. | Optional context only. Provider failures or stale values must not block core Nobitex data or independently authorize trades. |
| `notifications.py` | Bale text/photo notification helpers using environment variables. | Adapt the notification interface to Worker runtime secrets; do not copy credentials or use Python-specific networking unchanged. |
| `test_*.py` | Unit/regression tests for data parsing, trend/indicator logic, market context, and scanner selection/alerts. | Port relevant tests and add simulation, ledger, order-book, risk and restart/recovery tests. |
| `.github/workflows/nobitex-scan.yml` | Test + manual/push scanner workflow; cache-based scanner state. | Not the target runtime. Do not copy its cache-based persistence or GitHub Actions schedule into the virtual trader. |

## Verified scanner behavior at review time

- The latest inspected scanner workflow run (`48321666754`, 2026-12-09) completed successfully.
- Its unit-test step passed: 35 tests.
- The live scanner step reported 161 eligible RLS markets, 45 candle candidates, 45 successful candle scans, 10 forming setups, and 0 Bale notifications in that run.
- A forming/watch setup is not itself alertable. The alert helper only sends for `momentum_alert` and `buy_confirmed` stages.
- The main scanner workflow file currently has `workflow_dispatch` and `push` triggers, but no `schedule` trigger. A separate `schedule-diagnostic.yml` runs every 15 minutes but only prints scheduler diagnostics; it does not run the market scanner. This differs from the README's statement that the scanner workflow is scheduled every five minutes.
- The scanner state is stored in `data/state` using GitHub Actions cache. The inspected run restored a cache of about 2 MB compressed, with a state file around 18 MB. The scanner README itself warns that cache data in a public repository may be accessible to readers. This storage approach must not be reused for a user's private virtual portfolio.

## Existing target-repository baseline

The target currently has:
- `virtual_trader/risk.py`: position sizing with fee and slippage assumptions and a risk-budget/allocation cap.
- `virtual_trader/trailing_stop.py`: ATR/support initial stop and monotonic trailing-stop state; a stop trigger is not represented as a completed fill.
- A core test file and a GitHub Actions test workflow.

The target workflow run `48321520725` completed successfully on 2026-12-09. Its log confirms 9 tests passed. This validates only the current risk-sizing and trailing-stop core, not a complete trader.

## Important missing capabilities for a real paper-trading simulator

The scanner is an alerting system, not an execution simulator. The inspected scanner modules do not implement:
1. Order-book depth, spread-aware executable prices, or market impact.
2. Virtual limit/market orders, partial fills, expiry, queue conservatism, or cancellation.
3. A cash/asset ledger, reservations for open orders, realized/unrealized P&L, and restart-safe trade history.
4. Integration of trailing-stop triggers with a simulated exit execution and fill accounting.
5. Portfolio-level exposure/correlation limits, daily loss controls, or a complete risk policy.
6. Five-minute open-position monitoring independent of new scanner candidates.
7. Private, durable per-instance state and isolated Bale configuration on Cloudflare.

These are first-class target modules, not features to be assumed from the scanner.

## Recommended target architecture

Keep the target independent and separate responsibilities:

- `market_data/`: RLS market list/stats, OHLCV, and order-book snapshots (read-only).
- `analysis/`: validated candle normalization, indicators, market structure, multi-timeframe setup scoring, optional market breadth/global context.
- `portfolio/`: virtual cash, asset balances, reservations, position sizing, exposure and risk limits.
- `execution/`: conservative virtual order lifecycle, order-book walk, partial fills, fees, spread, slippage, expiry and cancellation.
- `positions/`: open-position monitoring, initial stop, monotonic trailing stop, exit trigger and simulated exit.
- `storage/`: D1 schema, migrations, idempotency keys, transactional ledger and recovery.
- `notifications/`: Bale alerts and periodic performance reports using Cloudflare secrets.
- `worker/`: scheduled handlers; frequent open-position checks and independent evaluation of new candidates.

The existing `risk.py` and `trailing_stop.py` remain the initial target core. Their callers must be built and tested; neither module alone opens or closes a virtual position.

## Migration rules

1. Preserve the scanner repository and the old private repository; do not edit either as part of this migration.
2. Reimplement selected scanner capabilities in the target rather than importing from another repository at runtime.
3. For each adopted algorithm, record its source path, the reason for adoption, any changed thresholds, and tests.
4. Never copy scanner cache/state files, personal data, secrets, or live notification credentials.
5. Do not connect any real trading endpoint. All order and fill behavior must remain simulated.
6. Before enabling scheduled trading simulations, test data gaps, stale prices, order-book failures, duplicate events, partial fills, Worker retries, and D1 transaction recovery.

## Review status

This is a source inventory and architecture mapping, not a completed migration. No scanner code has been imported into the target by this review. Next implementation step: define the target's read-only Nobitex market-data and order-book interfaces, then port and test the scanner's pure candle/indicator/trend functions behind those interfaces.
