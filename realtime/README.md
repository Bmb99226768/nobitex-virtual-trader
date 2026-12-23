# Realtime stream sidecar (isolated staging only)

This is a separate Cloudflare Worker and SQLite-backed Durable Object. The staging deployment workflow deploys it as `nobitex-realtime-stream` and binds it only to `nobitex-virtual-trader-staging`. Each startup uses a fresh v3 Durable Object identity after rotating the internal service token and stops the previous v2 coordinator to avoid stale constructor secrets. It is intentionally isolated from the production Python paper-trader Worker.

## What it does

- Connects to Nobitex's public Centrifugo WebSocket endpoint.
- Starts with `public:market-stats-all`; Nobitex publishes market-stat keys such as `btc-irt`, which are normalized internally to `BTCIRT`. It then subscribes to canonical uppercase channels such as `public:trades-BTCIRT` across the eligible IRT universe; it must not derive trade/candle channel names from market-stats keys such as `btc-irt` or `btc-rls`. A 5-minute candle channel is added only after a symbol becomes a watch candidate, preserving channel capacity for market-wide trade discovery.
- Converts exchange Rials to Toman at the input boundary and enforces the strict price filter (> 1,000 and < 500,000 Toman).
- Respects the 450-subscription-per-connection limit. If the universe exceeds the channel budget, all markets remain visible through the market-stats stream; overflow symbols rotate into the next connection session using a persisted fair cursor.
- Responds to empty-object ping frames, deduplicates publications, reconnects with exponential backoff, and rotates the outbound connection before the documented 15-minute Durable Object residency boundary.
- Emits bounded `market_watch` events only. Every event explicitly has `entry_authorized: false`.
- Forwards each watch event through the `PAPER_ENGINE` service binding to the Python Worker route `POST /internal/market-watch`. The Python handler re-fetches current public market data, re-runs the complete multi-timeframe analysis and paper execution gates, and persists only virtual portfolio changes.

## Control API

All control endpoints require `Authorization: Bearer <STREAM_CONTROL_TOKEN>`.

The sidecar also requires:
- A `PAPER_ENGINE` service binding to a separately provisioned `nobitex-virtual-trader-staging` Worker. The sidecar config intentionally does not point at Production.
- A separate staging Python Worker configuration with its own staging D1 database. Never bind this test sidecar to the production D1 database.
- A `STREAM_INTERNAL_TOKEN` secret on both staging Workers. The sidecar sends it only over the internal service binding; the Python Worker checks it before processing a watch event.
- Staging Bale credentials should be separately configured or notifications should remain disabled during initial verification. Do not reuse production notification secrets without explicit approval.

- `POST /start` — start or recover the stream.
- `POST /stop` — stop the stream and clear its alarm.
- `GET /health` — connection health and pipeline counters.
- `GET /snapshot` — current status.
- `GET /events?after=<sequence>&limit=<1..1000>` — read queued early-watch events.
- `POST /retry` — retry undelivered watch events.
- `POST /ack` with JSON `{"through_sequence":123}` — acknowledge consumed events.

The event queue is bounded to 5,000 watch events. Each record exposes `delivery_status` and a bounded paper-engine result. `/ack` removes only delivered records. `POST /retry` retries pending/failed records. The response exposes dropped-event counts; consumers must check this value and recover rather than assuming a lossless queue.

## Local validation

Run with Node.js 22:

```sh
node --test realtime/*.test.js
```

## Deployment boundary

The staging deployment workflow deploys the Python Worker, the separate realtime sidecar, and starts the stream. The production config `wrangler.jsonc` does not reference this sidecar and must remain separate.

The startup workflow now runs a read-only direct probe against the canonical BTCIRT/DOGEIRT trade channels, waits for all public trade subscriptions to be acknowledged, and requires at least one actual trade publication before it declares the stream healthy. A successful deployment or a connected health response alone proves only that the Worker started and received market snapshots; it does **not** prove position-watch events are being emitted or events are reaching the Python paper engine. Before treating realtime execution as operational, the startup workflow also verifies that a recent position-watch event is marked delivered and processed by the staging Python paper engine. Continue to verify fresh-price analysis, D1 persistence, and an end-to-end paper exit.

The staging workflow must continue to:
1. Apply migrations only to the staging D1 database.
2. Deploy the Python Worker as `nobitex-virtual-trader-staging`; never reuse production D1 or production Cron.
3. Use separate random `STREAM_CONTROL_TOKEN` and `STREAM_INTERNAL_TOKEN` secrets.
4. Verify the `PAPER_ENGINE` service binding targets only `nobitex-virtual-trader-staging`.
5. Deploy the sidecar only after the staging Python Worker is healthy.
6. Verify real trade publications, position-watch events, authenticated forwarding, D1 persistence, notification behavior, and dropped-event metrics.
7. Keep production integration separate and do not enable real orders.

No account, wallet, private channel, or exchange order API is used.
