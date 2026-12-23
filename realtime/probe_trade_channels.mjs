// Read-only live probe for Nobitex's documented public trade channels.
// Run with Node.js 22: node realtime/probe_trade_channels.mjs
const URL = "wss://ws.nobitex.ir/connection/websocket";
const CHANNELS = ["public:trades-BTCIRT", "public:trades-DOGEIRT"];
const TIMEOUT_MS = 45_000;

if (typeof WebSocket !== "function") {
  throw new Error("Node.js WebSocket global is unavailable");
}

const socket = new WebSocket(URL);
const acknowledged = new Set();
const publications = new Map(CHANNELS.map(channel => [channel, 0]));
let connected = false;
let finished = false;
let timer;

function finish(code, message) {
  if (finished) return;
  finished = true;
  clearTimeout(timer);
  console.log(JSON.stringify({
    ok: code === 0,
    message,
    connected,
    acknowledged: [...acknowledged],
    publications: Object.fromEntries(publications),
  }));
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
    try { frame = JSON.parse(line); }
    catch { finish(1, "invalid_json_frame"); return; }

    if (Object.keys(frame).length === 0) {
      socket.send("{}");
      continue;
    }
    if (frame.error) {
      finish(1, "centrifugo_error");
      return;
    }
    if (frame.id === 1 && frame.connect) {
      connected = true;
      CHANNELS.forEach((channel, index) => {
        socket.send(JSON.stringify({
          id: index + 2,
          subscribe: { channel },
        }));
      });
      continue;
    }
    if (Number.isSafeInteger(frame.id) && frame.subscribe) {
      const channel = CHANNELS[frame.id - 2];
      if (channel) acknowledged.add(channel);
      continue;
    }
    const channel = frame.push?.channel;
    if (channel && publications.has(channel)) {
      publications.set(channel, publications.get(channel) + 1);
      finish(0, "live_public_trade_received");
      return;
    }
  }
});

socket.addEventListener("error", () => finish(1, "websocket_error"));
socket.addEventListener("close", () => {
  if (!finished) finish(1, "websocket_closed_before_trade");
});
timer = setTimeout(() => finish(1, "no_trade_publication_within_timeout"), TIMEOUT_MS);
