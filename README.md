# Nobitex Virtual Trader

An independent paper-trading project for Nobitex spot markets.

## Safety boundary

- This project is for virtual trading only.
- It must use public/read-only market data endpoints.
- Do not add real order-placement endpoints or trading API credentials.
- Never commit secrets, personal tokens, Baleh bot credentials, or private account data.
- Runtime state and personal configuration must be stored outside this public repository.

## Current status

The repository is being initialized from the isolated virtual-trader prototype. The current scope includes position-risk calculations, ATR/support-based initial stops, monotonic trailing-stop state, and unit tests. Market-data integration, realistic order simulation, persistent storage, Cloudflare Workers scheduling, and notifications are not implemented yet.

## Design constraints

- Initial virtual capital: 5,000,000 toman.
- Maximum simultaneous open positions: 3.
- No requirement to keep all virtual capital invested.
- Monitor open positions every five minutes.
- Cloudflare Workers is the intended runtime/scheduler; GitHub is source control, not the trading runtime.

## Disclaimer

Paper-trading results are simulations and do not guarantee real execution prices or outcomes.
