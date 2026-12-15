import { CentrifugoClient } from "./centrifugo_client.js";
import { MarketStreamPipeline } from "./market_stream_pipeline.js";

const ALARM_ROTATION_MS = 13 * 60 * 1000;
const MAX_QUEUED_WATCH_EVENTS = 5000;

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
 * exposes a bounded queue of early WATCH events for a later authenticated
 * consumer. It has no trading, account, wallet, or D1 access.
 */
export class NobitexStreamCoordinator {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
    this.client = null;
    this.pipeline = null;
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
    if (!authorized(request, this.env.STREAM_CONTROL_TOKEN)) {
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
    if (path === "/ack" && request.method === "POST") {
      let body;
      try { body = await request.json(); } catch { return json({ ok: false, error: "invalid_json" }, 400); }
      const through = Number(body?.through_sequence);
      if (!Number.isSafeInteger(through) || through < 0) {
        return json({ ok: false, error: "invalid_sequence" }, 400);
      }
      this.events = this.events.filter(item => item.sequence > through);
      await this._persistQueue();
      return json({ ok: true, pendingCount: this.events.length });
    }
    return json({ ok: false, error: "not_found" }, 404);
  }

  _healthSnapshot() {
    const lastMessageAt = this.status.lastMessageAt;
    const stale = this.running && (!lastMessageAt || Date.now() - lastMessageAt > 60_000);
    return {
      running: this.running,
      ...this.status,
      stale,
      pipeline: this.pipeline?.snapshot() || null,
      pendingWatchEvents: this.events.length,
      droppedWatchEvents: this.droppedEvents,
      entry_authorized: false,
    };
  }

  async _start() {
    this.running = true;
    await this.ctx.storage.put("running", true);
    if (!this.client) {
      this.pipeline = new MarketStreamPipeline({
        onChannels: channels => {
          try { this.client?.addChannels(channels); }
          catch (error) { this._recordError(error); }
        },
        onEvent: event => {
          if (event?.type === "market_watch") this._appendWatchEvent(event);
        },
      });
      this.client = new CentrifugoClient({
        onPublication: publication => {
          this.status.lastMessageAt = Date.now();
          return this.pipeline.handlePublication(publication);
        },
        onState: state => this._recordState(state),
        onError: error => this._recordError(error),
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
    this.client.rotate();
    await this.ctx.storage.setAlarm(Date.now() + ALARM_ROTATION_MS);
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
    const item = { sequence: this.nextSequence++, ...event };
    this.events.push(item);
    if (this.events.length > MAX_QUEUED_WATCH_EVENTS) {
      const excess = this.events.length - MAX_QUEUED_WATCH_EVENTS;
      this.events.splice(0, excess);
      this.droppedEvents += excess;
    }
    void this._persistQueue();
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
    const id = env.STREAM_COORDINATOR.idFromName("nobitex-public-markets");
    return env.STREAM_COORDINATOR.get(id).fetch(request);
  },
};
