import test from "node:test";
import assert from "node:assert/strict";
import { CentrifugoClient } from "./centrifugo_client.js";

class FakeSocket {
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this.listeners = new Map();
  }
  addEventListener(name, callback) {
    const list = this.listeners.get(name) || [];
    list.push(callback);
    this.listeners.set(name, list);
  }
  emit(name, event = {}) {
    for (const callback of this.listeners.get(name) || []) callback(event);
  }
  open() {
    this.readyState = 1;
    this.emit("open");
  }
  message(data) { this.emit("message", { data }); }
  close(code = 1000, reason = "closed") {
    if (this.readyState >= 2) return;
    this.readyState = 3;
    this.emit("close", { code, reason });
  }
  send(data) { this.sent.push(data); }
}

class FakeTimers {
  constructor() { this.next = 1; this.tasks = new Map(); }
  setTimeout(callback, delay) {
    const id = this.next++;
    this.tasks.set(id, { callback, delay });
    return id;
  }
  clearTimeout(id) { this.tasks.delete(id); }
  runSoonest() {
    const entry = [...this.tasks.entries()].sort((a, b) => a[1].delay - b[1].delay)[0];
    assert.ok(entry, "expected a scheduled timer");
    this.tasks.delete(entry[0]);
    entry[1].callback();
  }
}

test("connects, subscribes, answers pings, deduplicates pushes, and reconnects", () => {
  const sockets = [];
  const timers = new FakeTimers();
  const publications = [];
  const states = [];
  const activities = [];
  const client = new CentrifugoClient({
    webSocketFactory: url => {
      const socket = new FakeSocket(url);
      sockets.push(socket);
      return socket;
    },
    timers,
    random: () => 0,
    rotateAfterMs: 780000,
    onPublication: item => publications.push(item),
    onState: item => states.push(item.state),
    onActivity: item => activities.push(item.lastMessageAt),
  });

  client.start(["public:market-stats-all", "public:trades-BTCIRT"]);
  assert.equal(sockets.length, 1);
  sockets[0].open();
  assert.deepEqual(JSON.parse(sockets[0].sent[0]), { id: 1, connect: {} });

  sockets[0].message('{"id":1,"connect":{"client":"test-client"}}');
  assert.equal(client.state, "connected");
  assert.deepEqual(sockets[0].sent.slice(1).map(JSON.parse), [
    { id: 2, subscribe: { channel: "public:market-stats-all" } },
    { id: 3, subscribe: { channel: "public:trades-BTCIRT" } },
  ]);
  sockets[0].message('{"id":2,"subscribe":{"recoverable":false}}\n{"id":3,"subscribe":{"recoverable":false}}');
  sockets[0].message("{}");
  assert.equal(sockets[0].sent.at(-1), "{}");

  const push = '{"push":{"channel":"public:trades-BTCIRT","pub":{"offset":7,"data":"{\\"price\\":\\"100000\\"}"}}}';
  sockets[0].message(push);
  sockets[0].message(push);
  assert.equal(publications.length, 1);
  assert.equal(publications[0].data.price, "100000");
  assert.ok(activities.length >= 5);

  sockets[0].close(1006, "network lost");
  assert.equal(client.state, "reconnecting");
  timers.runSoonest();
  assert.equal(sockets.length, 2);
  sockets[1].open();
  sockets[1].message('{"id":1,"connect":{"client":"test-client-2"}}');
  assert.equal(sockets[1].sent.length, 3);
  assert.deepEqual(states.slice(0, 4), ["connecting", "handshaking", "connected", "disconnected"]);
  client.stop();
  assert.equal(client.state, "stopped");
});

test("rejects private channels and subscriptions above the connection cap", () => {
  const client = new CentrifugoClient({ maxChannels: 2, webSocketFactory: () => new FakeSocket("wss://test") });
  assert.throws(() => client.start(["private:trades"]), /public/);
  client.start(["public:market-stats-all", "public:trades-BTCIRT"]);
  assert.throws(() => client.addChannels(["public:candle-BTCIRT-5"]), /cap exceeded/);
  client.stop();
});

test("handshake and heartbeat timeouts fail closed and schedule reconnect", () => {
  const sockets = [];
  const timers = new FakeTimers();
  const client = new CentrifugoClient({
    webSocketFactory: url => {
      const socket = new FakeSocket(url);
      sockets.push(socket);
      return socket;
    },
    timers,
    random: () => 0,
    handshakeTimeoutMs: 10000,
    heartbeatTimeoutMs: 75000,
  });
  client.start(["public:market-stats-all"]);
  sockets[0].open();
  timers.runSoonest();
  assert.equal(client.state, "reconnecting");
  client.stop();

  const secondTimers = new FakeTimers();
  const secondSockets = [];
  const second = new CentrifugoClient({
    webSocketFactory: url => {
      const socket = new FakeSocket(url);
      secondSockets.push(socket);
      return socket;
    },
    timers: secondTimers,
    random: () => 0,
  });
  second.start(["public:market-stats-all"]);
  secondSockets[0].open();
  secondSockets[0].message('{"id":1,"connect":{"client":"heartbeat-test"}}');
  secondTimers.runSoonest();
  assert.equal(second.state, "reconnecting");
  second.stop();
});
