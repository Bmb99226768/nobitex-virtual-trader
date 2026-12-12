# GitHub Actions paper-analysis runner

## Current mode

`.github/workflows/virtual-trader-cycle.yml` is manual-dispatch only. It has
no cron schedule and does not run until explicitly started. The job checks out
`feature/analysis-engine-port`, runs one bounded analysis cycle, and writes
the resulting wave/cursor state through the authenticated Cloudflare Worker
bridge. It does not create, modify or submit any real Nobitex order.

## Required GitHub Actions secrets

Configure these in the repository's Actions secrets:

- `CLOUDFLARE_STATE_URL`: HTTPS origin of the deployed Worker, without
  `/internal/state`.
- `CLOUDFLARE_STATE_TOKEN`: same secret value as the Worker
  `INTERNAL_API_TOKEN`.
- `BALE_BOT_TOKEN`: optional until Bale delivery is ready.
- `BALE_CHAT_ID`: optional until Bale delivery is ready.

Do not put any of these values in source code, workflow YAML, issue comments or
logs. Nobitex credentials are neither required nor supported; only public
market-data endpoints are used.

## First manual run prerequisites

Do not start the workflow until all of these are true:

1. A D1 database has been created in the intended Cloudflare account.
2. The real D1 database ID is configured as Worker binding `DB`.
3. Migrations `0001_init.sql`, `0002_paper_broker_persistence.sql`,
   `0003_scan_cursor.sql` and `0004_position_recovery_metadata.sql` have been
   applied remotely.
4. The Worker has been deployed with secret `INTERNAL_API_TOKEN`.
5. The matching GitHub Actions secrets above have been configured.
6. The Worker `GET /internal/state` endpoint has been verified to return a
   default portfolio with 5,000,000 Toman and max three positions.

## Manual test

Open Actions -> Nobitex Virtual Trader Cycle -> Run workflow. Start with batch
size 1 or 2. Confirm the run reports `paper_orders_executed: 0`,
`trading_enabled: false`, and a saved D1 version. Then inspect the D1
portfolio and scan cursor before increasing the batch.

## Scheduling

Cron is intentionally absent. Add a five-minute schedule only after repeated
manual cycles prove D1 persistence, version-conflict handling, retry behavior,
Bale delivery, runtime duration and restart recovery. A rotating batch of 8
markets does not scan the full eligible universe every five minutes; it
prioritizes open positions and fairly rotates the remaining IRT markets.
