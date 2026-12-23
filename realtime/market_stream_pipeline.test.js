test("malformed trade values are counted and ignored without stopping the stream", () => {
  const events = [];
  const pipeline = new MarketStreamPipeline({ onEvent: event => events.push(event) });
  pipeline.handlePublication({
    channel: "public:market-stats-all",
    data: { "aaa-irt": {
      latest: "120000", volumeSrc: "1000", volumeDst: "120000000",
      dayChange: "1.2", bestBuy: "119000", bestSell: "121000", isClosed: false,
    } },
  }, 1_800_000_000_000);
  const result = pipeline.handlePublication({
    channel: "public:trades-AAAIRT",
    data: { price: "0", time: 1_800_000_000_000, type: "buy", volume: "1" },
  }, 1_800_000_000_000);
  assert.equal(result.type, "ignored_malformed_trade");
  assert.equal(pipeline.counters.malformed, 1);
  assert.equal(pipeline.counters.trades, 0);
});

import test from "node:test";
import assert from "node:assert/strict";
import { MarketStreamPipeline } from "./market_stream_pipeline.js";

function stats() {
  return {
    "aaa-rls": {
      latest: "120000", volumeSrc: "1000", volumeDst: "120000000",
      dayChange: "1.2", bestBuy: "119000", bestSell: "121000", isClosed: false,
    },
    "below-rls": {
      latest: "10000", volumeSrc: "10", volumeDst: "100000", dayChange: "0",
    },
    "btc-usdt": {
      latest: "1000000", volumeSrc: "1", volumeDst: "1000000", dayChange: "0",
    },
  };
}

test("discovers all eligible markets and subscribes only public market channels", () => {
  let channels = [];
  const events = [];
  const pipeline = new MarketStreamPipeline({
    onChannels: value => { channels = value; },
    onEvent: value => events.push(value),
  });
  const result = pipeline.handlePublication({
    channel: "public:market-stats-all", data: stats(),
  }, 1_800_000_000_000);

  assert.equal(result.eligibleMarketCount, 1);
  assert.deepEqual(channels, [
    "public:market-stats-all",
    "public:trades-AAAIRT",
  ]);
  assert.equal(events[0].entry_authorized, false);
  assert.equal(pipeline.snapshot().eligibleMarketCount, 1);
});

test("raises an early watch from live trade acceleration and positive buy flow only", () => {
  const events = [];
  const addedChannels = [];
  const pipeline = new MarketStreamPipeline({
    onEvent: event => events.push(event),
    onChannels: channels => addedChannels.push(...channels),
  });
  const base = 1_800_000_000_000;
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, base);

  const prices = [10000, 10010, 10020, 10030, 10040, 10050, 10060, 10100];
  let result;
  for (let i = 0; i < prices.length; i += 1) {
    const timestampMs = base + i * 8000;
    result = pipeline.handlePublication({
      channel: "public:trades-AAAIRT",
      data: {
        price: String(prices[i] * 10),
        time: timestampMs,
        type: i < 6 ? "buy" : "sell",
        volume: "1",
      },
    }, timestampMs);
  }
  assert.equal(result.type, "market_watch");
  assert.equal(result.stage, "early_watch");
  assert.equal(result.symbol, "AAAIRT");
  assert.ok(result.returnsPercent["1m"] >= 0.8);
  assert.ok(result.buyShare1m >= 0.52);
  assert.equal(result.entry_authorized, false);
  assert.equal(events.filter(item => item.type === "market_watch").length, 1);
  assert.ok(addedChannels.includes("public:candle-AAAIRT-5"));
});

test("does not promote an ineligible market or authorize a trade", () => {
  const pipeline = new MarketStreamPipeline();
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, 1000000);
  const result = pipeline.handlePublication({
    channel: "public:trades-BELOWIRT",
    data: { price: "10000", time: 1000000, type: "buy", volume: "100" },
  }, 1000000);
  assert.equal(result.type, "ignored_ineligible_trade");
  assert.equal(pipeline.snapshot().entry_authorized, false);
});

test("normalizes live 5-minute candle updates without treating them as entry approval", () => {
  const events = [];
  const pipeline = new MarketStreamPipeline({ onEvent: event => events.push(event) });
  const nowMs = 1_800_000_100_000;
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, nowMs);
  const candle = pipeline.handlePublication({
    channel: "public:candle-AAAIRT-5",
    data: { t: 1_800_000_000, o: 120000, h: 122000, l: 119000, c: 121000, v: 50 },
  }, nowMs);
  assert.equal(candle.type, "candle_update");
  assert.equal(candle.close, 12100);
  assert.equal(candle.entry_authorized, false);
  assert.equal(events.at(-1).type, "candle_update");
});

test("rejects stale trades and out-of-order candle updates", () => {
  const pipeline = new MarketStreamPipeline();
  const nowMs = 1_800_000_100_000;
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, nowMs);

  const staleTrade = pipeline.handlePublication({
    channel: "public:trades-AAAIRT",
    data: { price: "120000", time: nowMs - 121_000, type: "buy", volume: "1" },
  }, nowMs);
  assert.equal(staleTrade.type, "ignored_stale_trade");

  const first = pipeline.handlePublication({
    channel: "public:candle-AAAIRT-5",
    data: { t: 1_800_000_000, o: 120000, h: 121000, l: 119000, c: 120500, v: 10 },
  }, nowMs);
  assert.equal(first.type, "candle_update");

  const older = pipeline.handlePublication({
    channel: "public:candle-AAAIRT-5",
    data: { t: 1_799_999_900, o: 120000, h: 121000, l: 119000, c: 120400, v: 9 },
  }, nowMs);
  assert.equal(older.type, "ignored_out_of_order_candle");
});


test("emits throttled position-watch events for tracked open positions", () => {
  const events = [];
  const pipeline = new MarketStreamPipeline({
    onEvent: event => events.push(event),
    clock: () => 1_800_000_000_000,
  });
  pipeline.setPrioritySymbols(["AAAIRT"]);
  const base = 1_800_000_000_000;
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, base);
  const trade = (time, price) => pipeline.handlePublication({
    channel: "public:trades-AAAIRT",
    data: { price: String(price * 10), time, type: "sell", volume: "1" },
  }, time);
  trade(base, 10000);
  trade(base + 1000, 9990);
  trade(base + 5000, 9980);
  const monitored = events.filter(item => item.type === "position_watch");
  assert.equal(monitored.length, 2);
  assert.equal(monitored[0].stage, "position_tick");
  assert.equal(monitored[0].entry_authorized, false);
  assert.equal(monitored[1].timestampMs, base + 5000);
  assert.equal(pipeline.snapshot().trackedOpenPositionCount, 1);
  assert.equal(pipeline.snapshot().counters.positionWatchEvents, 2);
});


test("rechecks an active impulse on a timer even without another price extension", () => {
  const events = [];
  const pipeline = new MarketStreamPipeline({ onEvent: event => events.push(event) });
  const base = 1_800_000_000_000;
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, base);
  const send = (time, price) => pipeline.handlePublication({
    channel: "public:trades-AAAIRT",
    data: { price: String(price * 10), time, type: "buy", volume: "1" },
  }, time);
  const prices = [10000, 10010, 10020, 10030, 10040, 10050, 10060, 10100];
  for (let i = 0; i < prices.length; i += 1) send(base + i * 8000, prices[i]);
  const first = events.filter(item => item.type === "market_watch");
  assert.equal(first.length, 1);
  send(base + 56_000 + 5000, 10110);
  assert.equal(events.filter(item => item.type === "market_watch").length, 1);
  send(base + 56_000 + 15_000, 10110);
  const refreshed = events.filter(item => item.type === "market_watch");
  assert.equal(refreshed.length, 2);
  assert.equal(refreshed[1].recheck, true);
});


test("keeps a tracked open position subscribed after it leaves the eligible universe", () => {
  const channels = [];
  const pipeline = new MarketStreamPipeline({ onChannels: value => channels.push(value) });
  const base = 1_800_000_000_000;
  pipeline.handlePublication({ channel: "public:market-stats-all", data: stats() }, base);
  pipeline.setPrioritySymbols(["AAAIRT"]);
  pipeline.markets.delete("AAAIRT");
  const priority = pipeline.setPrioritySymbols(["AAAIRT"]);
  assert.deepEqual(priority, ["AAAIRT"]);
  assert.ok(pipeline.snapshot().trackedOpenPositionCount === 1);
  assert.ok(channels.at(-1).includes("public:trades-AAAIRT"));
});
