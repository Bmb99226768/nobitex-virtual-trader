# Nobitex Virtual Trader

Independent, paper-only trading research system for Nobitex Spot RLS markets.

## Safety boundary

- Virtual trading only; no real order-placement endpoint exists.
- Market data is public/read-only.
- No account, wallet, authentication or trading API credentials are used.
- Never commit Bale bot tokens, chat IDs, Cloudflare secrets or personal data.
- Runtime portfolio state must live in the private Cloudflare D1 instance, not in this public source repository.

## Current development status

The project now contains the ported multi-timeframe analysis engine, 24–96h wave measurements, stateful early-wave alert classification, candidate scoring, order-book-based market paper fills, position supervision, Persian reporting, a Bale sender adapter and a D1 schema migration.

This does **not** mean the production system is complete. D1 persistence is not yet wired into the Worker, scheduled market scanning and limit-order lifecycle remain unfinished, and Cloudflare deployment/Cron/Bale delivery have not been verified. See [implementation status](docs/implementation-status.md) for the exact implemented and outstanding items.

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
