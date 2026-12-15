# Realtime Nobitex Market Stream — Architecture Decision

Status: prototype planning; not deployed.

## Goal

Reduce opportunity-detection latency without replacing full-universe coverage or weakening paper-trading entry/risk gates.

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
- Do not enable Fossil/delta order-book mode until a correct decoder and recovery tests exist.

Source: official Nobitex API documentation, `source/includes/_websocket.md`.

## Runtime decision

The current production application is a Python Cloudflare Worker. Cloudflare's current Workers protocol matrix does not list outbound WebSockets as a supported plain-Worker outbound protocol. Cloudflare Durable Objects can create outbound WebSocket client connections, but outbound connections do not use WebSocket hibernation. An active outbound connection keeps a Durable Object resident for at most 15 minutes before ordinary eviction rules apply.

Therefore, do not attempt to hold the Nobitex socket inside the existing scheduled Python Worker invocation. Prototype a separate JavaScript Durable Object stream sidecar. Keep the existing Python analysis/paper-trading engine as the decision authority.

## Proposed data flow

1. A stream coordinator obtains the complete public market-stats snapshot/updates.
2. Apply the existing eligibility rules to every IRT market: strictly greater than 1,000 and strictly less than 500,000 Toman.
3. Keep all eligible markets in discovery; maintain a bounded priority watchlist based on fresh price acceleration and volume/demand evidence.
4. Subscribe only priority symbols to trades and short candle channels. Subscribe to order books only when needed for a candidate or open position, after a REST snapshot. Respect the 450-subscription connection cap.
5. Forward normalized, timestamped market events to the existing paper engine through an authenticated internal service binding or durable queue. Never let the stream sidecar place trades.
6. The Python engine retains all multi-timeframe confirmation, spread/liquidity, position sizing, stop/trailing, fee/slippage, and three-open-position rules.
7. If the stream is stale or disconnected, mark it unhealthy and use the existing REST scan as a fallback; never treat stale data as a fresh entry signal.

## Required reliability behavior

- Explicit Centrifugo connect and subscribe acknowledgements.
- Ping/pong response to empty JSON frames within the documented 25-second window.
- Exponential reconnect backoff with jitter and resubscription.
- Event deduplication using channel + publication offset where present, plus event timestamps.
- Reject malformed payloads, out-of-order candle timestamps, and stale data.
- Persist/recover watchlist state; do not assume in-memory state survives reconnects or runtime eviction.
- Rotate/reconnect the outbound socket before the 15-minute outbound-connection residency boundary, then verify actual lifecycle behavior in a deployed test environment before relying on it.
- Track last-message time, reconnect count, subscription count, dropped/duplicate events, processing latency, and source timestamps.

## Prototype acceptance gates

1. Unit-test Centrifugo framing, connect/subscribe acknowledgements, ping handling, market-stats parsing, symbol normalization, eligibility filtering, event deduplication, and reconnect state transitions.
2. Use a local/mock Centrifugo-compatible server for deterministic integration tests.
3. Verify one market's stats, trades, and 5-minute candle feed before scaling the watchlist.
4. Measure event-to-analysis latency and verify that no entry can be opened from a surge/watch event alone.
5. Verify the stream can restart/reconnect without losing eligible-universe discovery or duplicating paper orders.
6. Only after these pass, propose a separate staging deployment and obtain explicit approval. Do not modify the existing production Worker, cron, D1 schema/data, secrets, or live-trading settings in this prototype.

## Invariants

- Paper trading only; no real exchange orders.
- `trading_enabled=false` remains enforced.
- Maximum three simultaneous open positions.
- Starting virtual capital remains 5,000,000 Toman.
- Eligible-market discovery covers the full IRT universe, not a hard-coded sample.
- Cash is allowed to remain idle when no qualified setup exists.
