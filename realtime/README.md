# Realtime stream sidecar (prototype only)

This is a separate Cloudflare Worker and SQLite-backed Durable Object. It is intentionally isolated from the existing Python paper-trader Worker.

## What it does

- Connects to Nobitex's public Centrifugo WebSocket endpoint.
- Starts with `public:market-stats-all`; Nobitex publishes Rial market keys such as `btc-rls`, which are normalized internally to `BTCIRT`. It then subscribes to the matching lowercase `*-rls` public trade channels across the eligible IRT universe. A 5-minute candle channel is added only after a symbol becomes a watch candidate, preserving channel capacity for market-wide trade discovery.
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

This sidecar and the Python `/internal/market-watch` handler are committed to this isolated branch but **neither is deployed**. The separate config `realtime/wrangler.jsonc` is intentionally not referenced by the production `wrangler.jsonc`.

Before any deployment:
1. Confirm Durable Objects availability/pricing on the account.
2. Create a new staging D1 database, copy `wrangler.staging.template.jsonc` to a deployment config, and replace its database ID with the new staging database ID. Apply migrations only to that staging database.
3. Deploy the Python Worker with that staging config as `nobitex-virtual-trader-staging`; do not reuse the production D1 database or production Cron.
4. Set new random `STREAM_CONTROL_TOKEN` and `STREAM_INTERNAL_TOKEN` secrets on the sidecar; set the matching `STREAM_INTERNAL_TOKEN` on the staging Python Worker.
5. Verify the `PAPER_ENGINE` service binding targets only `nobitex-virtual-trader-staging`.
6. Deploy the sidecar only after the staging Python Worker is healthy.
7. Verify actual Nobitex connection, heartbeat, initial market snapshot, reconnect/rotation, authenticated event forwarding, staging D1 persistence, safe notification behavior, and dropped-event metrics.
8. Only after a separate approval, consider production integration. Do not enable real orders.

No account, wallet, private channel, D1, or exchange order API is used.
