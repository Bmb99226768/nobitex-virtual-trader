# Cloudflare D1 paper-state persistence

## What is implemented

- `storage.d1_repository.D1PaperRepository` loads and restores the paper broker.
- The adapter persists portfolio cash/version/sequence, open positions, strategy identity, original and trailing stop state,
  explosive partial-exit state, orders, fills, completed trades and early-wave alert state.
- A D1 `batch()` groups a state transition and its ledger writes into one atomic
  transaction.
- An optimistic version guard rejects stale writers. The guard uses a SQLite
  CHECK constraint so a stale write rolls back the complete D1 batch.
- Orders are updated only when changed; fills and completed trades are inserted
  once using deterministic SHA-256 keys. This avoids rewriting the full ledger
  on every scan.
- The in-memory broker remains the domain model. D1 is the durable source of
  truth between Worker invocations.

## Required D1 migration

Apply both migrations in order:

1. `migrations/0001_init.sql`
2. `migrations/0002_paper_broker_persistence.sql`
3. `migrations/0003_scan_cursor.sql`
4. `migrations/0004_position_recovery_metadata.sql`

The second migration adds broker restoration fields and the write guard. Do not
apply it manually more than once; use Wrangler's migration tracking.

## Configure the Worker binding

The repository is intentionally not connected to a made-up database ID. After
creating the D1 database in the correct Cloudflare account, add the returned
database ID to `wrangler.jsonc`:

```jsonc
{
  "d1_databases": [
    {
      "binding": "DB",
      "database_name": "nobitex-virtual-trader-state",
      "database_id": "PASTE_THE_REAL_DATABASE_ID_HERE",
      "migrations_dir": "migrations"
    }
  ]
}
```

The Python Worker accesses this binding as `self.env.DB`.

Then apply the migrations to the remote database:

```bash
npx wrangler d1 migrations apply nobitex-virtual-trader-state --remote
```

Do not deploy the scheduled trading cycle until the D1 binding and both remote
migrations have been verified.

## Adapter contract

```python
repository = D1PaperRepository(self.env.DB)
broker = await repository.load()
wave_states = await repository.load_wave_states()
# Analyze markets and update wave_states here.
# Perform only paper-broker state transitions here.
await repository.save(
    broker, timestamp=scheduled_timestamp, wave_states=wave_states
)
```

A new database returns the agreed initial paper balance of 5,000,000 toman and
version zero. The first successful save creates the durable portfolio row.
Every subsequent save must follow a fresh `load()`; stale versions fail closed.

## Verification

`tests/test_d1_repository.py` runs the actual migration SQL against SQLite and
uses a D1-compatible test double to verify:

- initial portfolio creation and restore in a new repository instance;
- persistence of partial exits, stop flags and a single aggregated closed trade;
- rollback of a stale concurrent writer, including its event row;
- no duplicate fills/orders on repeated saves;
- durable scan-cursor recovery for rotating market batches.

These are local integration tests against SQLite semantics. They do not prove
that a live Cloudflare D1 database has been created, bound, migrated or tested.
Those Cloudflare account steps remain outstanding.


## GitHub Actions state bridge

The compute runner is intended to run outside Cloudflare. The Worker therefore
exposes a small authenticated state endpoint at `/internal/state`:

- `GET` returns the broker snapshot, wave states, scan cursor and optimistic
  repository version.
- `POST` accepts a complete virtual-state snapshot plus the version read at
  the start of the cycle. The Worker reloads D1 and rejects stale versions
  with HTTP 409 before saving.
- Both methods require `Authorization: Bearer <INTERNAL_API_TOKEN>`.
- The token is a Cloudflare Worker secret, not a repository variable or source
  file. The endpoint returns no data without the token.
- The endpoint only serializes the paper broker. It has no Nobitex account,
  wallet or real-order API.

Before use, configure the D1 binding named `DB` and add a Worker secret named
`INTERNAL_API_TOKEN`. The GitHub Actions workflow must receive the matching
URL/token as repository secrets. Neither secret is committed here.

The bridge code is implemented and its payload validation is unit-tested, but
it is not live until the D1 database, remote migrations, Worker deployment and
matching GitHub secrets are configured and end-to-end tested.
