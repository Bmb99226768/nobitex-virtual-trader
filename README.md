# Nobitex Virtual Trader

Independent, paper-only trading research system for Nobitex Spot RLS markets.

## Safety boundary

- Virtual trading only; no real order-placement endpoint exists.
- Market data is public/read-only.
- No account, wallet, authentication or trading API credentials are used.
- Never commit Bale bot tokens, chat IDs, Cloudflare secrets or personal data.
- Runtime portfolio state must live in the private Cloudflare D1 instance, not in this public source repository.

## Current development status

The project now contains the ported multi-timeframe analysis engine, early-wave and explosive-momentum detection, order-book-based paper execution, position supervision, Persian reporting, a Bale sender adapter, and a transactional D1 repository adapter with migration tests.

This does **not** mean the production system is complete. The D1 adapter is implemented and tested against SQLite semantics but is not yet bound to a live Cloudflare D1 database. Scheduled market scanning, full cycle orchestration, limit-order lifecycle, and Cloudflare deployment/Cron/Bale delivery remain unfinished. See [implementation status](docs/implementation-status.md) and [D1 persistence setup](docs/d1-persistence.md).

## Agreed baseline

- Initial virtual capital: 5,000,000 toman.
- Maximum simultaneous open positions: 3.
- Only Nobitex RLS/IRT spot markets.
- Market price filter: strictly above 1,000 and below 500,000 toman.
- Analysis timeframes: 5m, 15m, 1h and 4h.
- Open positions are intended to be monitored every five minutes.
- No requirement to keep all virtual capital invested.
- Risk-budget percentages remain configurable until explicitly approved.

## Development

Run tests with:

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

## Important

Paper-trading results are simulations. Public order-book depth does not reveal queue position, and simulated fills cannot guarantee real execution prices or outcomes.
