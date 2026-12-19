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

The production workflow and full-universe paper-analysis runner are implemented, and the Worker configuration declares a 15-minute dispatch cron. Live operation is not yet fully verified: the Cloudflare Worker deployment, remote D1 binding and migrations, GitHub/Cloudflare secrets, a complete scheduled cycle and Bale delivery still require end-to-end confirmation. Resting limit-order lifecycle and five-day report scheduling are not implemented. See [implementation status](docs/implementation-status.md) and [D1 persistence setup](docs/d1-persistence.md).

## Agreed baseline

- Initial virtual capital: 5,000,000 toman.
- Maximum simultaneous open positions: 3.
- Only Nobitex RLS/IRT spot markets.
- Market price filter: strictly above 1,000 and below 500,000 toman.
- Analysis timeframes: 5m, 15m, 1h and 4h.
- Target position-monitoring interval is five minutes; the current Worker cron is 15 minutes, so the five-minute target is not yet met.
- No requirement to keep all virtual capital invested.
- Risk-budget percentages remain configurable until explicitly approved.

## Development

Run tests with:

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

## Important

Paper-trading results are simulations. Public order-book depth does not reveal queue position, and simulated fills cannot guarantee real execution prices or outcomes.
