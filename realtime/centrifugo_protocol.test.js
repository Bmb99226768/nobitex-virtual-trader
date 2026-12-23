import test from "node:test";
import assert from "node:assert/strict";
import {
  BoundedDeduper, buildSubscriptionPlan, connectCommand, decodeCentrifugoFrames,
  extractPublication, normalizeMarketSymbol, parseCandle, parseMarketStatsAll,
  parseTrade, publicationDeduplicationKey, subscribeCommand, toStreamMarketKey,
} from "./centrifugo_protocol.js";

test("decodes newline-delimited Centrifugo frames and ignores heartbeat whitespace", () => {
  const frames = decodeCentrifugoFrames('{"id":1,"connect":{}}\n\n{"push":{"channel":"public:trades-BTCIRT","pub":{"data":"{}"}}}');
  assert.equal(frames.length, 2);
  assert.deepEqual(connectCommand(), { id: 1, connect: {} });
});

test("rejects malformed frames and private subscriptions", () => {
  assert.throws(() => decodeCentrifugoFrames("{broken"), /Malformed/);
  assert.throws(() => subscribeCommand("private:trades", 2), /public/);
});

test("normalizes Nobitex RLS keys to internal IRT symbols and back", () => {
  assert.equal(normalizeMarketSymbol("btc-rls"), "BTCIRT");
  assert.equal(normalizeMarketSymbol("btc-irt"), "BTCIRT");
  assert.equal(normalizeMarketSymbol("ETHIRT"), "ETHIRT");
  assert.equal(normalizeMarketSymbol("BTCUSDT"), null);
  assert.equal(toStreamMarketKey("BTCIRT"), "BTCIRT");
});

test("parses market-stats-all, converts Rials to Toman, and enforces strict price bounds", () => {
  const markets = parseMarketStatsAll({
    "alt-rls": { latest: "25000", volumeSrc: "2", volumeDst: "50000000", dayChange: "3.2" },
    "btc-rls": { latest: "300000000", volumeSrc: "2", volumeDst: "600000000", dayChange: "3.2" },
    "low-rls": { latest: "10000", volumeSrc: "1", volumeDst: "10000" },
    "high-rls": { latest: "5000000", volumeSrc: "1", volumeDst: "10000" },
    "closed-rls": { latest: "120000", volumeSrc: "1", volumeDst: "120000", isClosed: true },
    "eth-usdt": { latest: "1000000", volumeSrc: "1", volumeDst: "10000" },
  });
  assert.equal(markets.length, 5);
  assert.equal(markets[0].symbol, "ALTIRT");
  assert.equal(markets[0].priceToman, 2500);
  assert.equal(markets[0].volumeQuoteToman, 5000000);
  assert.equal(markets[0].eligible, true);
  assert.equal(markets[1].symbol, "BTCIRT");
  assert.equal(markets[1].priceToman, 30000000);
  assert.equal(markets[1].eligible, false);
  assert.equal(markets[2].symbol, "CLOSEDIRT");
  assert.equal(markets[2].eligible, false);
  assert.equal(markets[3].eligible, false);
});

test("parses public trades and OHLC candle payloads into Toman", () => {
  const trade = parseTrade({ price: "125000", time: 1760000000000, type: "buy", volume: "4" }, "btc-rls");
  assert.deepEqual(trade, {
    symbol: "BTCIRT", side: "buy", priceToman: 12500,
    volume: 4, timestampMs: 1760000000000,
  });
  const candle = parseCandle({ t: 1760000000, o: 100000, h: 120000, l: 90000, c: 115000, v: 10 }, "btc-irt");
  assert.equal(candle.open, 10000);
  assert.equal(candle.close, 11500);
  assert.equal(candle.time, 1760000000);
});

test("extracts publications and deduplicates by Centrifugo offset", () => {
  const publication = extractPublication({
    push: { channel: "public:trades-BTCIRT", pub: { offset: 10, data: '{"price":"100000"}' } },
  });
  assert.equal(publication.data.price, "100000");
  const key = publicationDeduplicationKey(publication);
  const deduper = new BoundedDeduper(2);
  assert.equal(deduper.seen(key), false);
  assert.equal(deduper.seen(key), true);
  assert.equal(deduper.seen("b"), false);
  assert.equal(deduper.seen("c"), false);
  assert.equal(deduper.keys.size, 2);
});

test("keeps all-market discovery and respects the 450-channel cap with rotating overflow", () => {
  const markets = Array.from({ length: 500 }, (_, i) => ({
    symbol: `COIN${String(i).padStart(3, "0")}IRT`, eligible: true,
  }));
  const plan = buildSubscriptionPlan(markets, { prioritySymbols: ["COIN229IRT"] });
  assert.equal(plan.channels[0], "public:market-stats-all");
  assert.equal(plan.channels.length, 450);
  assert.equal(plan.subscribedSymbols.length, 449);
  assert.equal(plan.subscribedSymbols[0], "COIN229IRT");
  assert.equal(plan.deferredSymbols.length, 51);
  assert.ok(plan.channels.every(channel => channel.startsWith("public:")));
  assert.ok(plan.channels.includes("public:trades-COIN000IRT"));
  assert.ok(plan.channels.every(channel => !/-rls$/.test(channel)));
  const rotated = buildSubscriptionPlan(markets, { cursor: plan.nextCursor });
  assert.equal(rotated.channels.length, 450);
  assert.ok(rotated.subscribedSymbols.includes(plan.deferredSymbols[0]));
});
