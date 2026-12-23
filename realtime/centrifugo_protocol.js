/**
 * Pure Centrifugo/Nobitex public-stream protocol helpers.
 *
 * No account credentials, private channels, or order-placement code belong here.
 * Prices arrive in Rials and are normalized to Toman at this boundary.
 */

export const NOBITEX_WS_URL = "wss://ws.nobitex.ir/connection/websocket";
export const MAX_CHANNELS_PER_CONNECTION = 450;
export const MIN_PRICE_TOMAN = 1000;
export const MAX_PRICE_TOMAN = 500000;
export const RIALS_PER_TOMAN = 10;

export class StreamProtocolError extends Error {
  constructor(message) {
    super(message);
    this.name = "StreamProtocolError";
  }
}

function finiteNumber(value, field) {
  const number = Number(value);
  if (!Number.isFinite(number)) {
    throw new StreamProtocolError(`Invalid numeric field: ${field}`);
  }
  return number;
}

function objectPayload(value, field = "publication") {
  let parsed = value;
  if (typeof parsed === "string") {
    try {
      parsed = JSON.parse(parsed);
    } catch {
      throw new StreamProtocolError(`Invalid JSON in ${field}`);
    }
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new StreamProtocolError(`Expected object payload in ${field}`);
  }
  return parsed;
}

export function decodeCentrifugoFrames(raw) {
  if (typeof raw !== "string") {
    throw new StreamProtocolError("WebSocket frame must be text");
  }
  const frames = [];
  for (const line of raw.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    try {
      const frame = JSON.parse(trimmed);
      if (!frame || typeof frame !== "object" || Array.isArray(frame)) {
        throw new Error("not an object");
      }
      frames.push(frame);
    } catch {
      throw new StreamProtocolError("Malformed Centrifugo JSON frame");
    }
  }
  return frames;
}

export function connectCommand(id = 1) {
  return { id, connect: {} };
}

export function subscribeCommand(channel, id) {
  if (typeof channel !== "string" || !channel.startsWith("public:")) {
    throw new StreamProtocolError("Only public Nobitex channels are allowed");
  }
  if (!Number.isSafeInteger(id) || id < 1) {
    throw new StreamProtocolError("Subscription command id must be positive");
  }
  return { id, subscribe: { channel } };
}

export function normalizeMarketSymbol(raw) {
  if (typeof raw !== "string") return null;
  const match = raw.trim().toUpperCase().match(/^([A-Z0-9]+)-?(?:IRT|RLS)$/);
  return match ? `${match[1]}IRT` : null;
}

export function toStreamMarketKey(rawSymbol) {
  // Nobitex market-stats-all uses lowercase keys such as "btc-irt",
  // but trades/candle subscriptions require the canonical uppercase symbol
  // (for example public:trades-BTCIRT and public:candle-BTCIRT-5).
  const symbol = normalizeMarketSymbol(rawSymbol);
  if (!symbol) throw new StreamProtocolError("Invalid IRT market symbol");
  return symbol;
}

export function parseMarketStatsAll(rawData) {
  const snapshot = objectPayload(rawData, "market-stats-all");
  const markets = [];
  for (const [marketKey, raw] of Object.entries(snapshot)) {
    const symbol = normalizeMarketSymbol(marketKey);
    if (!symbol || !raw || typeof raw !== "object" || Array.isArray(raw)) continue;
    try {
      const priceToman = finiteNumber(raw.latest, `${marketKey}.latest`) / RIALS_PER_TOMAN;
      if (priceToman <= 0) continue;
      const volumeSrc = finiteNumber(raw.volumeSrc ?? 0, `${marketKey}.volumeSrc`);
      const volumeQuoteToman = finiteNumber(raw.volumeDst ?? 0, `${marketKey}.volumeDst`) / RIALS_PER_TOMAN;
      if (volumeSrc < 0 || volumeQuoteToman < 0) continue;
      markets.push({
        symbol,
        priceToman,
        dayChangePercent: finiteNumber(raw.dayChange ?? 0, `${marketKey}.dayChange`),
        volumeSrc,
        volumeQuoteToman,
        bestBuyToman: raw.bestBuy == null ? null : finiteNumber(raw.bestBuy, `${marketKey}.bestBuy`) / RIALS_PER_TOMAN,
        bestSellToman: raw.bestSell == null ? null : finiteNumber(raw.bestSell, `${marketKey}.bestSell`) / RIALS_PER_TOMAN,
        isClosed: raw.isClosed === true || raw.isClosed === "true" || raw.isClosed === 1,
        eligible: priceToman > MIN_PRICE_TOMAN && priceToman < MAX_PRICE_TOMAN &&
          !(raw.isClosed === true || raw.isClosed === "true" || raw.isClosed === 1),
      });
    } catch {
      // Ignore one malformed market without discarding the full-market snapshot.
    }
  }
  return markets.sort((a, b) => a.symbol.localeCompare(b.symbol));
}

export function parseTrade(rawData, symbol) {
  const raw = objectPayload(rawData, "trade");
  const normalizedSymbol = normalizeMarketSymbol(symbol);
  if (!normalizedSymbol) throw new StreamProtocolError("Invalid trade symbol");
  const side = String(raw.type || "").toLowerCase();
  if (side !== "buy" && side !== "sell") {
    throw new StreamProtocolError("Trade side must be buy or sell");
  }
  const priceToman = finiteNumber(raw.price, "trade.price") / RIALS_PER_TOMAN;
  const volume = finiteNumber(raw.volume, "trade.volume");
  const timestampMs = finiteNumber(raw.time, "trade.time");
  if (priceToman <= 0 || volume <= 0 || timestampMs <= 0) {
    throw new StreamProtocolError("Trade values must be positive");
  }
  return { symbol: normalizedSymbol, side, priceToman, volume, timestampMs };
}

export function parseCandle(rawData, symbol, resolution = "5") {
  const raw = objectPayload(rawData, "candle");
  const normalizedSymbol = normalizeMarketSymbol(symbol);
  if (!normalizedSymbol) throw new StreamProtocolError("Invalid candle symbol");
  const timestamp = finiteNumber(raw.t, "candle.t");
  const open = finiteNumber(raw.o, "candle.o") / RIALS_PER_TOMAN;
  const high = finiteNumber(raw.h, "candle.h") / RIALS_PER_TOMAN;
  const low = finiteNumber(raw.l, "candle.l") / RIALS_PER_TOMAN;
  const close = finiteNumber(raw.c, "candle.c") / RIALS_PER_TOMAN;
  const volume = finiteNumber(raw.v, "candle.v");
  if (!Number.isSafeInteger(timestamp) || timestamp <= 0 ||
      Math.min(open, high, low, close) <= 0 || volume < 0 ||
      high < Math.max(open, close, low) || low > Math.min(open, close, high)) {
    throw new StreamProtocolError("Invalid candle OHLCV values");
  }
  return { symbol: normalizedSymbol, resolution: String(resolution), time: timestamp,
    open, high, low, close, volume };
}

export function extractPublication(frame) {
  const push = frame?.push;
  if (!push || typeof push.channel !== "string" || !push.pub) return null;
  return {
    channel: push.channel,
    offset: push.pub.offset ?? null,
    data: objectPayload(push.pub.data, push.channel),
  };
}

export function publicationDeduplicationKey(publication) {
  if (!publication || typeof publication.channel !== "string") {
    throw new StreamProtocolError("Invalid publication");
  }
  if (publication.offset !== null && publication.offset !== undefined) {
    return `${publication.channel}:offset:${publication.offset}`;
  }
  return `${publication.channel}:data:${JSON.stringify(publication.data)}`;
}

export class BoundedDeduper {
  constructor(limit = 20000) {
    if (!Number.isSafeInteger(limit) || limit < 1) throw new RangeError("limit must be positive");
    this.limit = limit;
    this.keys = new Set();
  }
  seen(key) {
    if (this.keys.has(key)) return true;
    this.keys.add(key);
    if (this.keys.size > this.limit) this.keys.delete(this.keys.values().next().value);
    return false;
  }
}

export function buildSubscriptionPlan(markets, {
  maxChannels = MAX_CHANNELS_PER_CONNECTION,
  prioritySymbols = [],
  cursor = "",
} = {}) {
  if (!Number.isSafeInteger(maxChannels) || maxChannels < 1 || maxChannels > MAX_CHANNELS_PER_CONNECTION) {
    throw new RangeError("maxChannels must be between 1 and 450");
  }
  const symbols = [...new Set((markets || [])
    .filter(item => item && item.eligible === true && normalizeMarketSymbol(item.symbol))
    .map(item => normalizeMarketSymbol(item.symbol)))].sort();
  const priority = [...new Set(prioritySymbols.map(normalizeMarketSymbol).filter(Boolean))]
    .filter(symbol => symbols.includes(symbol));
  const remaining = symbols.filter(symbol => !priority.includes(symbol));
  const split = remaining.findIndex(symbol => symbol > String(cursor).toUpperCase());
  const rotated = split < 0 ? remaining : remaining.slice(split).concat(remaining.slice(0, split));
  const ordered = priority.concat(rotated);
  const prioritySet = new Set(priority);
  const channels = ["public:market-stats-all"];
  const subscribedSymbols = [];
  const deferredSymbols = [];
  let nextCursor = String(cursor || "").toUpperCase();
  for (const symbol of ordered) {
    if (channels.length + 1 <= maxChannels) {
      channels.push(`public:trades-${toStreamMarketKey(symbol)}`);
      subscribedSymbols.push(symbol);
      if (!prioritySet.has(symbol)) nextCursor = symbol;
    } else {
      deferredSymbols.push(symbol);
    }
  }
  return { channels, subscribedSymbols, deferredSymbols, nextCursor };
}
