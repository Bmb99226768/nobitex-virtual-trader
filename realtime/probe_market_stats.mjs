import { parseMarketStatsAll } from "./centrifugo_protocol.js";

const WS_URL = "wss://ws.nobitex.ir/connection/websocket";
const CHANNEL = "public:market-stats-all";
const timeoutMs = 20000;

function shape(value) {
  if (typeof value === "string") {
    try { value = JSON.parse(value); } catch { return { type: "string", parseableJson: false }; }
  }
  if (!value || typeof value !== "object") {
    return { type: typeof value, array: false };
  }
  const keys = Object.keys(value).slice(0, 20);
  const nested = {};
  for (const key of keys.slice(0, 8)) {
    const item = value[key];
    if (item && typeof item === "object" && !Array.isArray(item)) {
      nested[key] = Object.keys(item).slice(0, 20);
    }
  }
  const marketEntry = Object.entries(value).find(([key, item]) =>
    /IRT$/i.test(key) && item && typeof item === "object" && !Array.isArray(item)
  );
  return {
    type: "object",
    array: Array.isArray(value),
    topLevelKeys: keys,
    nestedObjectKeys: nested,
    firstIrtMarketKey: marketEntry?.[0] || null,
    firstIrtMarketFields: marketEntry ? Object.keys(marketEntry[1]).slice(0, 30) : [],
  };
}

const socket = new WebSocket(WS_URL);
let subscribed = false;
let finished = false;
const timer = setTimeout(() => finish(1, "Timed out waiting for market-stats-all publication"), timeoutMs);

function finish(code, message) {
  if (finished) return;
  finished = true;
  clearTimeout(timer);
  if (message) console.log(message);
  try { socket.close(); } catch {}
  process.exitCode = code;
}

socket.addEventListener("open", () => {
  socket.send(JSON.stringify({ id: 1, connect: {} }));
});

socket.addEventListener("message", event => {
  const raw = String(event.data);
  for (const line of raw.split("\n")) {
    if (!line.trim()) continue;
    let frame;
    try { frame = JSON.parse(line); } catch { continue; }
    if (Object.keys(frame).length === 0) {
      socket.send("{}");
      continue;
    }
    if (frame.id === 1 && frame.connect && !subscribed) {
      subscribed = true;
      socket.send(JSON.stringify({ id: 2, subscribe: { channel: CHANNEL } }));
      continue;
    }
    if (frame.error) {
      finish(1, JSON.stringify({ error: frame.error }));
      return;
    }
    if (frame.push?.channel === CHANNEL) {
      const parsedMarkets = parseMarketStatsAll(frame.push.pub?.data);
      const eligible = parsedMarkets.filter(item => item.eligible);
      console.log(JSON.stringify({
        channel: CHANNEL,
        publicationShape: shape(frame.push.pub?.data),
        parsedIrtMarketCount: parsedMarkets.length,
        eligibleIrtMarketCount: eligible.length,
        eligibleSymbolsSample: eligible.slice(0, 20).map(item => item.symbol),
        samplePricesToman: parsedMarkets.slice(0, 10).map(item => ({
          symbol: item.symbol, priceToman: item.priceToman, eligible: item.eligible,
        })),
        hasOffset: frame.push.pub?.offset != null,
      }, null, 2));
      finish(0);
      return;
    }
  }
});

socket.addEventListener("error", () => finish(1, "WebSocket transport error"));
socket.addEventListener("close", event => {
  if (!finished) finish(1, `WebSocket closed before market snapshot (code=${event.code})`);
});
