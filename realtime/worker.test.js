test("staging diagnostic position-watch forwards safely without authorizing entry", async () => {
  FakeSocket.instances = [];
  const previous = globalThis.WebSocket;
  globalThis.WebSocket = FakeSocket;
  try {
    const ctx = context();
    const forwarded = [];
    const env = {
      STREAM_CONTROL_TOKEN: "secret",
      STREAM_INTERNAL_TOKEN: "internal",
      PAPER_ENGINE: {
        async fetch(request) {
          if (request.method === "GET") {
            return new Response(JSON.stringify({ ok: true, open_position_symbols: [] }), {
              status: 200, headers: { "content-type": "application/json" },
            });
          }
          forwarded.push(await request.json());
          return new Response(JSON.stringify({
            ok: true, processed: true, paper_orders_executed: 0,
            open_position_symbols: [],
          }), {
            status: 200, headers: { "content-type": "application/json" },
          });
        },
      },
    };
    const coordinator = new NobitexStreamCoordinator(ctx, env);
    const started = await coordinator.fetch(request("/start", { method: "POST" }));
    assert.equal(started.status, 202);
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.message('{"id":1,"connect":{"client":"mock"}}');
    socket.message(push("public:market-stats-all", {
      "aaa-irt": {
        latest: "120000", volumeSrc: "1000", volumeDst: "120000000",
        dayChange: "1.2", bestBuy: "119000", bestSell: "121000", isClosed: false,
      },
    }, 1));

    const response = await coordinator.fetch(request("/test-position-watch", { method: "POST" }));
    const payload = await response.json();
    assert.equal(response.status, 200);
    assert.equal(payload.ok, true);
    assert.equal(payload.delivery_status, "delivered");
    assert.equal(payload.delivery_result.processed, true);
    assert.equal(payload.entry_authorized, false);
    assert.equal(forwarded.length, 1);
    assert.equal(forwarded[0].type, "position_watch");
    assert.equal(forwarded[0].symbol, "AAAIRT");
    assert.equal(forwarded[0].entry_authorized, false);
    assert.match(forwarded[0].reason, /no open position/);
    const stopped = await coordinator.fetch(request("/stop", { method: "POST" }));
    assert.equal(stopped.status, 200);
  } finally {
    if (previous === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = previous;
  }
});

import test from "node:test";
import assert from "node:assert/strict";
import streamWorker, { NobitexStreamCoordinator } from "./worker.js";

class FakeStorage {
  constructor() { this.values = new Map(); this.alarm = null; }
  async get(key) { return this.values.get(key); }
  async put(key, value) {
    if (arguments.length === 1 && key && typeof key === "object") {
      for (const [name, item] of Object.entries(key)) this.values.set(name, item);
    } else {
      this.values.set(key, value);
    }
  }
  async setAlarm(value) { this.alarm = value; }
  async deleteAlarm() { this.alarm = null; }
}

class FakeSocket {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this.listeners = new Map();
    FakeSocket.instances.push(this);
  }
  addEventListener(name, callback) {
    const list = this.listeners.get(name) || [];
    list.push(callback);
    this.listeners.set(name, list);
  }
  emit(name, event = {}) {
    for (const callback of this.listeners.get(name) || []) callback(event);
  }
  open() { this.readyState = 1; this.emit("open"); }
  message(data) { this.emit("message", { data }); }
  send(data) { this.sent.push(data); }
  close(code = 1000, reason = "closed") {
    if (this.readyState >= 2) return;
    this.readyState = 3;
    this.emit("close", { code, reason });
  }
}

function context() {
  const storage = new FakeStorage();
  return {
    storage,
    blockConcurrencyWhile: callback => callback(),
  };
}

function request(path, { method = "GET", token = "secret", body } = {}) {
  return new Request(`https://stream.test${path}`, {
    method,
    headers: {
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(body ? { "content-type": "application/json" } : {}),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
}

function push(channel, data, offset) {
  return JSON.stringify({
    push: { channel, pub: { offset, data: JSON.stringify(data) } },
  });
}

test("Durable Object authenticates control, starts public stream, queues watch events and acknowledges them", async () => {
  FakeSocket.instances = [];
  const previous = globalThis.WebSocket;
  const previousNow = Date.now;
  let fakeNow = previousNow();
  Date.now = () => fakeNow;
  globalThis.WebSocket = FakeSocket;
  try {
    const ctx = context();
    const forwarded = [];
    const env = {
      STREAM_CONTROL_TOKEN: "secret",
      STREAM_INTERNAL_TOKEN: "internal",
      PAPER_ENGINE: {
        async fetch(request) {
          if (request.method === "GET") {
            return new Response(JSON.stringify({ ok: true, open_position_symbols: [] }), {
              status: 200, headers: { "content-type": "application/json" },
            });
          }
          forwarded.push(await request.json());
          return new Response(JSON.stringify({
            ok: true, processed: true, paper_orders_executed: 0,
            open_position_symbols: ["AAAIRT"],
          }), {
            status: 200, headers: { "content-type": "application/json" },
          });
        },
      },
    };
    const coordinator = new NobitexStreamCoordinator(ctx, env);

    const denied = await coordinator.fetch(request("/health", { token: "" }));
    assert.equal(denied.status, 401);

    const started = await coordinator.fetch(request("/start", { method: "POST" }));
    assert.equal(started.status, 202);
    assert.equal(FakeSocket.instances.length, 1);
    assert.ok(ctx.storage.alarm);

    const socket = FakeSocket.instances[0];
    socket.open();
    socket.message('{"id":1,"connect":{"client":"mock"}}');
    socket.message(push("public:market-stats-all", {
      "aaa-irt": {
        latest: "120000", volumeSrc: "1000", volumeDst: "120000000",
        dayChange: "1.2", bestBuy: "119000", bestSell: "121000", isClosed: false,
      },
    }, 1));

    const base = Date.now() - 56_000;
    const prices = [10000, 10010, 10020, 10030, 10040, 10050, 10060, 10100];
    for (let i = 0; i < prices.length; i += 1) {
      socket.message(push("public:trades-AAAIRT", {
        price: String(prices[i] * 10),
        time: base + i * 8000,
        type: i < 6 ? "buy" : "sell",
        volume: "1",
      }, i + 2));
    }

    await new Promise(resolve => setTimeout(resolve, 0));
    const read = await coordinator.fetch(request("/events?after=0&limit=10"));
    const payload = await read.json();
    assert.equal(payload.events.length, 1);
    assert.equal(payload.events[0].type, "market_watch");
    assert.equal(payload.events[0].entry_authorized, false);
    assert.equal(payload.events[0].delivery_status, "delivered");
    assert.equal(forwarded.length, 1);
    assert.equal(forwarded[0].entry_authorized, false);

    fakeNow += 6000;
    socket.message(push("public:trades-AAAIRT", {
      price: "100900", time: fakeNow, type: "sell", volume: "1",
    }, 20));
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(forwarded.length, 2);
    assert.equal(forwarded[1].type, "position_watch");
    assert.equal(forwarded[1].stage, "position_tick");
    assert.equal(forwarded[1].entry_authorized, false);

    const latestRead = await coordinator.fetch(request("/events?after=0&limit=10"));
    const latestPayload = await latestRead.json();
    assert.equal(latestPayload.events.length, 2);
    const ack = await coordinator.fetch(request("/ack", {
      method: "POST", body: { through_sequence: latestPayload.events.at(-1).sequence },
    }));
    assert.equal(ack.status, 200);
    const empty = await coordinator.fetch(request("/events"));
    assert.equal((await empty.json()).events.length, 0);

    const stopped = await coordinator.fetch(request("/stop", { method: "POST" }));
    assert.equal(stopped.status, 200);
    assert.equal(ctx.storage.alarm, null);
  } finally {
    if (previous === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = previous;
    Date.now = previousNow;
  }
});


test("full event queue never evicts undelivered watch events", async () => {
  const coordinator = new NobitexStreamCoordinator(context(), {});
  coordinator.events = Array.from({ length: 5000 }, (_, index) => ({
    sequence: index + 1,
    delivery_status: "pending",
    type: "market_watch",
  }));
  coordinator.nextSequence = 5001;
  const appended = coordinator._appendWatchEvent({
    type: "market_watch",
    symbol: "AAAIRT",
    entry_authorized: false,
  });
  assert.equal(appended, null);
  assert.equal(coordinator.events.length, 5000);
  assert.equal(coordinator.events[0].sequence, 1);
  assert.equal(coordinator.events[4999].sequence, 5000);
  assert.equal(coordinator.droppedEvents, 1);
  assert.match(coordinator.status.lastError, /queue is full/);
});


test("realtime forwarding preserves bounded paper-engine diagnostics on failure", async () => {
  FakeSocket.instances = [];
  const previous = globalThis.WebSocket;
  globalThis.WebSocket = FakeSocket;
  try {
    const ctx = context();
    const env = {
      STREAM_CONTROL_TOKEN: "secret",
      STREAM_INTERNAL_TOKEN: "internal",
      PAPER_ENGINE: {
        async fetch(request) {
          if (request.method === "GET") {
            return new Response(JSON.stringify({ ok: true, open_position_symbols: [] }), {
              status: 200, headers: { "content-type": "application/json" },
            });
          }
          return new Response(JSON.stringify({
            ok: false,
            error: "market_watch_runtime_unavailable",
            error_type: "StateBridgeError",
            cause_type: "ValueError",
            detail: "unsupported state event type",
          }), {
            status: 503, headers: { "content-type": "application/json" },
          });
        },
      },
    };
    const coordinator = new NobitexStreamCoordinator(ctx, env);
    await coordinator.fetch(request("/start", { method: "POST" }));
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.message('{"id":1,"connect":{"client":"mock"}}');
    socket.message(push("public:market-stats-all", {
      "aaa-irt": {
        latest: "120000", volumeSrc: "1000", volumeDst: "120000000",
        dayChange: "1.2", bestBuy: "119000", bestSell: "121000", isClosed: false,
      },
    }, 1));
    const response = await coordinator.fetch(request("/test-position-watch", { method: "POST" }));
    const payload = await response.json();
    assert.equal(response.status, 502);
    assert.equal(
      payload.delivery_error,
      "paper engine returned HTTP 503: market_watch_runtime_unavailable (StateBridgeError) caused by ValueError — unsupported state event type",
    );
    await coordinator.fetch(request("/stop", { method: "POST" }));
  } finally {
    if (previous === undefined) delete globalThis.WebSocket;
    else globalThis.WebSocket = previous;
  }
});

test("public Worker authenticates control requests before routing to the Durable Object", async () => {
  const forwarded = [];
  const env = {
    STREAM_CONTROL_TOKEN: "edge-secret",
    STREAM_COORDINATOR: {
      idFromName(name) {
        return name;
      },
      get(id) {
        return {
          async fetch(request) {
            forwarded.push({
              id,
              path: new URL(request.url).pathname,
              verified: request.headers.get("x-stream-control-verified"),
            });
            return new Response(JSON.stringify({ ok: true }), {
              headers: { "content-type": "application/json" },
            });
          },
        };
      },
    },
  };

  const denied = await streamWorker.fetch(request("/health", { token: "wrong" }), env);
  assert.equal(denied.status, 401);
  assert.equal(forwarded.length, 0);

  const allowed = await streamWorker.fetch(request("/health", { token: "edge-secret" }), env);
  assert.equal(allowed.status, 200);
  assert.deepEqual(forwarded, [{
    id: "nobitex-public-markets-v5",
    path: "/health",
    verified: "true",
  }]);

  const legacyStop = await streamWorker.fetch(
    request("/stop-legacy", { method: "POST", token: "edge-secret" }), env,
  );
  assert.equal(legacyStop.status, 200);
  assert.deepEqual(forwarded[1], {
    id: "nobitex-public-markets",
    path: "/stop",
    verified: "true",
  });

  const legacyStopV2 = await streamWorker.fetch(
    request("/stop-legacy-v2", { method: "POST", token: "edge-secret" }), env,
  );
  assert.equal(legacyStopV2.status, 200);
  assert.deepEqual(forwarded[2], {
    id: "nobitex-public-markets-v2",
    path: "/stop",
    verified: "true",
  });

  const legacyStopV3 = await streamWorker.fetch(
    request("/stop-legacy-v3", { method: "POST", token: "edge-secret" }), env,
  );
  assert.equal(legacyStopV3.status, 200);
  assert.deepEqual(forwarded[3], {
    id: "nobitex-public-markets-v3",
    path: "/stop",
    verified: "true",
  });

  const legacyStopV4 = await streamWorker.fetch(
    request("/stop-legacy-v4", { method: "POST", token: "edge-secret" }), env,
  );
  assert.equal(legacyStopV4.status, 200);
  assert.deepEqual(forwarded[4], {
    id: "nobitex-public-markets-v4",
    path: "/stop",
    verified: "true",
  });
});
