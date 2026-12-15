# Realtime Nobitex Market Stream — Architecture Decision

Status: **implemented in an isolated draft branch; not deployed or live-verified.**

## Goal

Reduce opportunity-detection latency without losing full-universe discovery or weakening the existing paper-trading entry/risk gates.

## Confirmed upstream protocol

Nobitex documents a public Centrifugo WebSocket endpoint:

- `wss://ws.nobitex.ir/connection/websocket`
- Public connection handshake: `{"connect":{},"id":1}`
- Subscribe command: `{"id":2,"subscribe":{"channel":"public:market-stats-all"}}`
- Public channels require no account token.
- Empty JSON frames are ping requests and must be answered with `{}`; the server expects a response within 25 seconds.
- Maximum 450 channel subscriptions per connection and 100 simultaneous connections per IP.
- Relevant channels: `public:market-stats-all`, `public:trades-{SYMBOL}`, `public:candle-{SYMBOL}-{resolution}`, and `public:orderbook-{SYMBOL}`.
- Candle publications are periodic (approximately every 10 seconds); trade publications are event-driven.
- Order-book publications occur only when the book changes; obtain an initial REST snapshot before relying on updates.
- Fossil/delta order-book mode remains disabled.

Source: official Nobitex API documentation, `source/includes/_websocket.md`.

## Runtime decision

The existing production application is a Python Cloudflare Worker. Do not hold an outbound Nobitex socket inside the scheduled Python Worker invocation. The stream connection runs in a separate JavaScript Durable Object Worker. The Python Worker remains the only analysis and paper-execution authority.

## Implemented isolated data flow

1. The Durable Object subscribes to `public:market-stats-all` to discover the complete public IRT market universe.
2. It normalizes exchange Rials to Toman and applies the strict eligibility filter: price greater than 1,000 and less than 500,000 Toman; closed markets are excluded.
3. It subscribes to live public trade channels for the eligible universe, subject to the 450-channel limit. If the universe exceeds the limit, a persisted cursor rotates coverage fairly across 13-minute connection sessions.
4. A 5-minute candle channel is added only after a symbol becomes a watch candidate, preserving channel capacity for market-wide trade discovery.
5. The stream pipeline evaluates short-window price acceleration, actual buy/sell trade flow, relative traded value, and trade count. It emits `market_watch` events, never an order instruction.
6. Each watch event is forwarded through an authenticated Cloudflare service binding to `POST /internal/market-watch` on the Python Worker.
7. The Python handler rejects stale or invalid events, re-fetches current market stats, 5m/1h/4h candles and a fresh order book, then runs the existing multi-timeframe analysis, entry, spread/liquidity, risk, fee/slippage, position-limit, and paper-fill logic.
8. The Python handler persists only the virtual portfolio and sends Bale watch/virtual-fill notifications using the existing Bale integration.
9. If the stream is stale or disconnected, the existing scheduled REST scan remains the fallback. Stream events do not bypass the normal scan's decision gates.

## Implemented reliability behavior

- Explicit Centrifugo connect and subscribe commands/acknowledgements.
- Empty-object ping response.
- Handshake and heartbeat watchdogs.
- Exponential reconnect backoff with jitter and resubscription.
- Publication deduplication using channel + offset when present.
- Reject malformed payloads, stale trades, stale candles, and out-of-order candle timestamps.
- Durable Object event queue capped at 5,000 watch events; delivery state, retry endpoint, and dropped-event count are observable.
- Persisted fair cursor for overflow market rotation.
- 13-minute connection-session rotation to stay below the 15-minute outbound-connection residency boundary.
- Health snapshot includes connection state, last-message time, eligible/subscribed/deferred counts, pipeline counters, queue depth, and last error.

## Verification status

Automated tests cover:

- Centrifugo framing, public-channel restrictions, parsing and Rials/Toman conversion.
- Strict price boundaries and closed-market exclusion.
- 450-channel capacity and fair overflow rotation.
- Live trade watch detection and candidate-only candle subscriptions.
- Deduplication, reconnect, handshake/heartbeat watchdogs.
- Durable Object control authentication, queueing, and mocked service-binding forwarding.
- Python stale-event rejection, one-symbol REST re-analysis, D1 state persistence, and paper-only behavior.
- Python Worker bundle dry-run validation.

**Not yet verified:** a live Nobitex WebSocket session, actual Cloudflare Durable Object lifecycle in the account, real service-binding delivery, end-to-end event-to-analysis latency, and net paper-trading performance from stream-triggered entries. These require a separate staging deployment and must not be inferred from unit tests.

## Deployment boundary

The sidecar config is `realtime/wrangler.jsonc`; it is not referenced by the existing production `wrangler.jsonc`. The branch adds the Python route but does not deploy it.

Before any staging deployment:
1. Confirm Durable Objects availability and pricing on the account.
2. Configure a new `STREAM_CONTROL_TOKEN` on the sidecar.
3. Configure the same new `STREAM_INTERNAL_TOKEN` on the sidecar and Python Worker.
4. Verify the `PAPER_ENGINE` service binding targets the intended Python Worker.
5. Deploy only to a separate staging service and validate actual connection, heartbeat, fair rotation, forwarding, D1 persistence, Bale notifications, and queue recovery.
6. Obtain separate approval before any production integration. Do not enable real orders.

No production Worker, cron, D1 schema/data, secret, or live-trading setting has been changed.

## Invariants

- Paper trading only; no real exchange orders.
- `trading_enabled=false` and stream `entry_authorized=false` remain enforced.
- Maximum three simultaneous open positions.
- Starting virtual capital remains 5,000,000 Toman.
- Eligible-market discovery covers the full IRT universe, not a hard-coded sample.
- Cash is allowed to remain idle when no qualified setup exists.
