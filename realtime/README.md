# Realtime stream sidecar (prototype only)

This is a separate Cloudflare Worker and SQLite-backed Durable Object. It is intentionally isolated from the existing Python paper-trader Worker.

## What it does

- Connects to Nobitex's public Centrifugo WebSocket endpoint.
- Starts with `public:market-stats-all`, then subscribes to public trades and 5-minute candle channels for eligible IRT markets.
- Converts exchange Rials to Toman at the input boundary and enforces the strict price filter (> 1,000 and < 500,000 Toman).
- Respects the 450-subscription-per-connection limit. If the universe exceeds the channel budget, all markets remain visible through the market-stats stream and overflow symbols are reported for a later rotation.
- Responds to empty-object ping frames, deduplicates publications, reconnects with exponential backoff, and rotates the outbound connection before the documented 15-minute Durable Object residency boundary.
- Emits bounded `market_watch` events only. Every event explicitly has `entry_authorized: false`.

## Control API

All endpoints require `Authorization: Bearer <STREAM_CONTROL_TOKEN>`.

- `POST /start` — start or recover the stream.
- `POST /stop` — stop the stream and clear its alarm.
- `GET /health` — connection health and pipeline counters.
- `GET /snapshot` — current status.
- `GET /events?after=<sequence>&limit=<1..1000>` — read queued early-watch events.
- `POST /ack` with JSON `{"through_sequence":123}` — acknowledge consumed events.

The event queue is bounded to 5,000 watch events. The response exposes dropped-event counts; consumers must check this value and recover rather than assuming a lossless queue.

## Local validation

Run with Node.js 22:

```sh
node --test realtime/*.test.js
```

## Deployment boundary

This sidecar is **not deployed** and is not connected to the existing paper-trading engine yet. The separate config `realtime/wrangler.jsonc` is intentionally not referenced by the production `wrangler.jsonc`.

Before any deployment:
1. Confirm Durable Objects availability/pricing on the account.
2. Set a new random `STREAM_CONTROL_TOKEN` secret for this separate Worker.
3. Deploy only this sidecar as a staging service.
4. Verify actual Nobitex connection, heartbeat, initial market snapshot, reconnect/rotation, queue persistence, and dropped-event metrics.
5. Build and test the authenticated consumer bridge into the Python analysis engine.
6. Only after a separate approval, consider production integration. Do not enable real orders.

No account, wallet, private channel, D1, or exchange order API is used.
