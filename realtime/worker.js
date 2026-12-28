import { CentrifugoClient } from "./centrifugo_client.js";
import { MarketStreamPipeline } from "./market_stream_pipeline.js";

const ALARM_ROTATION_MS = 13 * 60 * 1000;
const MAX_QUEUED_WATCH_EVENTS = 5000;
const VERIFIED_CONTROL_HEADER = "x-stream-control-verified";

function json(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function authorized(request, token) {
  const supplied = request.headers.get("authorization") || "";
  return Boolean(token) && supplied === `Bearer ${token}`;
}

/**
 * Isolated Durable Object sidecar. It only receives public market data and
 * exposes a bounded audit queue and forwards early WATCH events to the
 * authenticated Python paper engine through a service binding. It has no
 * account, wallet, exchange-order, or D1 access.
 */
export class NobitexStreamCoordinator {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
    this.client = null;
    this.pipeline = null;
    this.forwardChain = Promise.resolve();
    this.lastPriorityRefreshAt = 0;
    this.running = false;
    this.events = [];
    this.nextSequence = 1;
    this.droppedEvents = 0;
    this.status = {
      state: "stopped",
      connected: false,
      lastMessageAt: null,
      lastError: null,
      startedAt: null,
    };
    this.ready = ctx.blockConcurrencyWhile(async () => {
      this.running = (await ctx.storage.get("running")) === true;
      this.events = (await ctx.storage.get("watch_events")) || [];
      this.nextSequence = (await ctx.storage.get("next_sequence")) || 1;
      this.droppedEvents = (await ctx.storage.get("dropped_events")) || 0;
      this.status = (await ctx.storage.get("status")) || this.status;
    });
  }

  async fetch(request) {
    await this.ready;
    if (request.headers.get(VERIFIED_CONTROL_HEADER) !== "true" &&
        !authorized(request, this.env.STREAM_CONTROL_TOKEN)) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    if (this.running && !this.client && path !== "/stop") await this._start();
    if (path === "/health" && request.method === "GET") {
      return json({ ok: true, ...this._healthSnapshot() });
    }
    if (path === "/start" && request.method === "POST") {
      await this._start();
      return json({ ok: true, ...this._healthSnapshot() }, 202);
    }
    if (path === "/stop" && request.method === "POST") {
      await this._stop();
      return json({ ok: true, ...this._healthSnapshot() });
    }
    if (path === "/snapshot" && request.method === "GET") {
      return json({ ok: true, ...this._healthSnapshot() });
    }
    if (path === "/test-position-watch" && request.method === "POST") {
      if (!this.pipeline) return json({ ok: false, error: "stream_not_ready" }, 503);
      const candidate = [...this.pipeline.markets.values()].find(item =>
        !this.pipeline.prioritySymbols.includes(item.symbol) &&
        Number.isFinite(Number(item.priceToman)) && Number(item.priceToman) > 0
      );
      if (!candidate) return json({ ok: false, error: "no_non_position_eligible_market" }, 409);
      const queued = this._appendWatchEvent({
        type: "position_watch",
        stage: "position_tick",
        symbol: candidate.symbol,
        timestampMs: Date.now(),
        lastPriceToman: Number(candidate.priceToman),
        entry_authorized: false,
        reason: "staging-only end-to-end forwarding probe; symbol has no open position",
      });
      if (!queued) return json({ ok: false, error: "watch_queue_unavailable" }, 503);
      this.forwardChain = this.forwardChain
        .then(async () => {
          await this._persistQueue();
          await this._forwardWatchEvent(queued);
        })
        .catch(error => this._recordError(error));
      await this.forwardChain;
      return json({
        ok: queued.delivery_status === "delivered" && queued.delivery_result?.processed === true,
        symbol: candidate.symbol,
        sequence: queued.sequence,
        delivery_status: queued.delivery_status,
        delivery_result: queued.delivery_result || null,
        delivery_error: queued.delivery_error || null,
        entry_authorized: false,
      }, queued.delivery_status === "delivered" ? 200 : 502);
    }

    if (path === "/events" && request.method === "GET") {
      const after = Math.max(0, Number(url.searchParams.get("after") || 0));
      const requestedLimit = Number(url.searchParams.get("limit") || 500);
      const limit = Math.min(1000, Math.max(1, Number.isFinite(requestedLimit) ? requestedLimit : 500));
      const events = this.events.filter(item => item.sequence > after).slice(0, limit);
      return json({
        ok: true,
        events,
        nextSequence: events.length ? events[events.length - 1].sequence : after,
        pendingCount: this.events.length,
        droppedEvents: this.droppedEvents,
      });
    }
    if (path === "/retry" && request.method === "POST") {
      await this.forwardChain;
      const pending = this.events.filter(item => item.delivery_status !== "delivered");
      for (const item of pending) await this._forwardWatchEvent(item);
      return json({ ok: true, retried: pending.length, ...this._healthSnapshot() });
    }
    if (path === "/ack" && request.method === "POST") {
      await this.forwardChain;
      let body;
      try { body = await request.json(); } catch { return json({ ok: false, error: "invalid_json" }, 400); }
      const through = Number(body?.through_sequence);
      if (!Number.isSafeInteger(through) || through < 0) {
        return json({ ok: false, error: "invalid_sequence" }, 400);
      }
      this.events = this.events.filter(item =>
        item.sequence > through || item.delivery_status !== "delivered"
      );
      await this._persistQueue();
      return json({ ok: true, pendingCount: this.events.length });
    }
    return json({ ok: false, error: "not_found" }, 404);
  }

  async _fetchPrioritySymbols() {
    const service = this.env.PAPER_ENGINE;
    const token = String(this.env.STREAM_INTERNAL_TOKEN || "");
    const stored = await this.ctx.storage.get("priority_symbols");
    if (!service || !token) return Array.isArray(stored) ? stored : [];
    try {
      const response = await service.fetch(new Request(
        "https://paper-engine/internal/stream-priorities",
        { method: "GET", headers: { authorization: `Bearer ${token}` } },
      ));
      const payload = await response.json();
      if (response.ok && payload?.ok === true &&
          Array.isArray(payload.open_position_symbols)) {
        const symbols = payload.open_position_symbols;
        await this.ctx.storage.put("priority_symbols", symbols);
        return symbols;
      }
    } catch (error) {
      this._recordError(error);
    }
    return Array.isArray(stored) ? stored : [];
  }

  async _refreshPrioritySymbols() {
    const symbols = await this._fetchPrioritySymbols();
    if (this.pipeline && JSON.stringify(symbols) !== JSON.stringify(this.pipeline.prioritySymbols)) {
      this.pipeline.setPrioritySymbols(symbols);
    }
  }

  _healthSnapshot() {
    const lastMessageAt = this.status.lastMessageAt;
    const stale = this.running && (!lastMessageAt || Date.now() - lastMessageAt > 60_000);
    return {
      running: this.running,
      ...this.status,
      stale,
      pipeline: this.pipeline?.snapshot() || null,
      stream: {
        clientState: this.client?.state || "stopped",
        subscribedChannelCount: this.client?.subscribed?.size || 0,
        pendingSubscriptionCount: this.client?.pendingSubscriptions?.size || 0,
      },
      pendingWatchEvents: this.events.length,
      droppedWatchEvents: this.droppedEvents,
      entry_authorized: false,
    };
  }

  async _start() {
    this.running = true;
    await this.ctx.storage.put("running", true);
    if (!this.client) {
      const marketCursor = (await this.ctx.storage.get("market_cursor")) || "";
      const prioritySymbols = await this._fetchPrioritySymbols();
      this.pipeline = new MarketStreamPipeline({
        cursor: marketCursor,
        prioritySymbols,
        onChannels: (channels, plan) => {
          if (plan && typeof plan.nextCursor === "string") {
            void this.ctx.storage.put("market_cursor", plan.nextCursor);
          }
          try { this.client?.addChannels(channels); }
          catch (error) { this._recordError(error); }
        },
        onEvent: event => {
          if (event?.type === "market_watch" || event?.type === "position_watch") {
            const queued = this._appendWatchEvent(event);
            if (queued) {
              this.forwardChain = this.forwardChain
                .then(async () => {
                  await this._persistQueue();
                  await this._forwardWatchEvent(queued);
                })
                .catch(error => this._recordError(error));
            }
          }
        },
      });
      this.client = new CentrifugoClient({
        onPublication: publication => {
          this.status.lastMessageAt = Date.now();
          if (Date.now() - this.lastPriorityRefreshAt >= 15_000) {
            this.lastPriorityRefreshAt = Date.now();
            void this._refreshPrioritySymbols();
          }
          return this.pipeline.handlePublication(publication);
        },
        onState: state => this._recordState(state),
        onActivity: activity => {
          this.status.lastMessageAt = activity.lastMessageAt;
        },
        onError: error => this._recordError(error),
        rotateAfterMs: ALARM_ROTATION_MS + 30_000,
      });
      this.status.startedAt = Date.now();
      this.client.start(["public:market-stats-all"]);
    }
    await this.ctx.storage.setAlarm(Date.now() + ALARM_ROTATION_MS);
    await this._persistStatus();
  }

  async _stop() {
    this.running = false;
    if (this.client) this.client.stop();
    this.client = null;
    this.pipeline = null;
    this.status.state = "stopped";
    this.status.connected = false;
    await this.ctx.storage.put("running", false);
    await this.ctx.storage.deleteAlarm();
    await this._persistStatus();
  }

  async alarm() {
    await this.ready;
    if (!this.running) return;
    if (!this.client) {
      await this._start();
      return;
    }
    await this.forwardChain;
    for (const item of this.events.filter(value => value.delivery_status !== "delivered")) {
      await this._forwardWatchEvent(item);
    }
    const nextCursor = this.pipeline?.plan?.nextCursor;
    if (typeof nextCursor === "string") {
      await this.ctx.storage.put("market_cursor", nextCursor);
    }
    this.client?.stop();
    this.client = null;
    this.pipeline = null;
    await this._start();
  }

  _recordState(state) {
    this.status.state = state.state;
    this.status.connected = state.state === "connected";
    this.status.lastMessageAt = state.lastMessageAt ?? this.status.lastMessageAt;
    this.status.retryCount = state.retryCount ?? 0;
    this.status.lastError = null;
    void this._persistStatus();
  }

  _recordError(error) {
    this.status.lastError = String(error?.message || error).slice(0, 300);
    void this._persistStatus();
  }

  _appendWatchEvent(event) {
    if (this.events.length >= MAX_QUEUED_WATCH_EVENTS) {
      const deliveredIndex = this.events.findIndex(
        item => item.delivery_status === "delivered",
      );
      if (deliveredIndex >= 0) {
        this.events.splice(deliveredIndex, 1);
        this.droppedEvents += 1;
      } else {
        this.droppedEvents += 1;
        this.status.lastError = "watch event queue is full; new event was not forwarded";
        void this._persistQueue();
        void this._persistStatus();
        return null;
      }
    }
    const item = { sequence: this.nextSequence++, delivery_status: "pending", ...event };
    this.events.push(item);
    return item;
  }

  async _forwardWatchEvent(item) {
    const service = this.env.PAPER_ENGINE;
    const token = String(this.env.STREAM_INTERNAL_TOKEN || "");
    if (!service || !token) {
      item.delivery_status = "not_configured";
      item.delivery_error = "PAPER_ENGINE service binding or STREAM_INTERNAL_TOKEN is missing";
      await this._persistQueue();
      return false;
    }
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const response = await service.fetch(new Request(
          "https://paper-engine/internal/market-watch",
          {
            method: "POST",
            headers: {
              "authorization": `Bearer ${token}`,
              "content-type": "application/json",
            },
            body: JSON.stringify(item),
          },
        ));
        let payload = {};
        try { payload = await response.json(); } catch { /* bounded generic failure below */ }
        if (response.ok && payload?.ok === true) {
          item.delivery_status = "delivered";
          item.delivered_at = Date.now();
          item.delivery_result = {
            processed: payload.processed === true,
            reason: payload.reason || null,
            paper_orders_executed: payload.paper_orders_executed || 0,
            state_version: payload.state_version || null,
          };
          if (Array.isArray(payload.open_position_symbols) && this.pipeline) {
            this.pipeline.setPrioritySymbols(payload.open_position_symbols);
            await this.ctx.storage.put("priority_symbols", payload.open_position_symbols);
          }
          delete item.delivery_error;
          await this._persistQueue();
          return true;
        }
        if (response.status === 409 && attempt < 2) {
          await new Promise(resolve => setTimeout(resolve, 400 * (2 ** attempt)));
          continue;
        }
        item.delivery_status = response.status === 409 ? "pending" : "failed";
        const errorCode = String(payload?.error || "unknown").slice(0, 80);
        const errorType = String(payload?.error_type || "").slice(0, 60);
        const causeType = String(payload?.cause_type || "").slice(0, 60);
        const detail = String(payload?.detail || "").replace(/\\s+/g, " ").slice(0, 160);
        item.delivery_error = `paper engine returned HTTP ${response.status}: ${errorCode}${errorType ? ` (${errorType})` : ""}${causeType ? ` caused by ${causeType}` : ""}${detail ? ` — ${detail}` : ""}`;
        await this._persistQueue();
        return false;
      } catch (error) {
        item.delivery_status = "pending";
        item.delivery_error = String(error?.message || error).slice(0, 200);
        await this._persistQueue();
        return false;
      }
    }
    return false;
  }

  async _persistQueue() {
    await this.ctx.storage.put({
      watch_events: this.events,
      next_sequence: this.nextSequence,
      dropped_events: this.droppedEvents,
    });
  }

  async _persistStatus() {
    await this.ctx.storage.put("status", this.status);
  }
}

export default {
  async fetch(request, env) {
    if (!authorized(request, env.STREAM_CONTROL_TOKEN)) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }
    const path = new URL(request.url).pathname.replace(/\/+$/, "") || "/";
    const legacyStop = path === "/stop-legacy" && request.method === "POST";
    const legacyStopV2 = path === "/stop-legacy-v2" && request.method === "POST";
    const legacyStopV3 = path === "/stop-legacy-v3" && request.method === "POST";
    const legacyStopV4 = path === "/stop-legacy-v4" && request.method === "POST";
    // Use a fresh Durable Object identity after rotating STREAM_INTERNAL_TOKEN.
    // Stop all previous identities before starting v5 so stale queues cannot
    // keep retrying old failed deliveries with captured environment bindings.
    const coordinatorName = legacyStop
      ? "nobitex-public-markets"
      : legacyStopV2
        ? "nobitex-public-markets-v2"
        : legacyStopV3
          ? "nobitex-public-markets-v3"
          : legacyStopV4
            ? "nobitex-public-markets-v4"
            : "nobitex-public-markets-v5";
    const id = env.STREAM_COORDINATOR.idFromName(coordinatorName);
    const headers = new Headers(request.headers);
    headers.set(VERIFIED_CONTROL_HEADER, "true");
    const internalRequest = legacyStop || legacyStopV2 || legacyStopV3 || legacyStopV4
      ? new Request(new URL("/stop", request.url), { method: "POST", headers })
      : new Request(request, { headers });
    return env.STREAM_COORDINATOR.get(id).fetch(internalRequest);
  },
};
