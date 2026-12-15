import {
  BoundedDeduper, decodeCentrifugoFrames, extractPublication,
  publicationDeduplicationKey, connectCommand, subscribeCommand,
  NOBITEX_WS_URL, MAX_CHANNELS_PER_CONNECTION,
} from "./centrifugo_protocol.js";

/**
 * Small injectable Centrifugo JSON-over-WebSocket client.
 * Uses public channels only and deliberately disables Fossil/delta mode.
 */
export class CentrifugoClient {
  constructor({
    url = NOBITEX_WS_URL,
    webSocketFactory = value => new WebSocket(value),
    onPublication = () => {},
    onState = () => {},
    onActivity = () => {},
    onError = () => {},
    timers = globalThis,
    random = Math.random,
    maxChannels = MAX_CHANNELS_PER_CONNECTION,
    rotateAfterMs = 13 * 60 * 1000,
    reconnectBaseMs = 1000,
    reconnectMaxMs = 30000,
    handshakeTimeoutMs = 10000,
    heartbeatTimeoutMs = 75000,
    dedupeLimit = 20000,
  } = {}) {
    if (!Number.isSafeInteger(maxChannels) || maxChannels < 1 || maxChannels > MAX_CHANNELS_PER_CONNECTION) {
      throw new RangeError("maxChannels must be between 1 and 450");
    }
    this.url = url;
    this.webSocketFactory = webSocketFactory;
    this.onPublication = onPublication;
    this.onState = onState;
    this.onActivity = onActivity;
    this.onError = onError;
    this.timers = timers;
    this.random = random;
    this.maxChannels = maxChannels;
    this.rotateAfterMs = rotateAfterMs;
    this.reconnectBaseMs = reconnectBaseMs;
    this.reconnectMaxMs = reconnectMaxMs;
    this.handshakeTimeoutMs = handshakeTimeoutMs;
    this.heartbeatTimeoutMs = heartbeatTimeoutMs;
    this.deduper = new BoundedDeduper(dedupeLimit);
    this.channels = new Set();
    this.subscribed = new Set();
    this.pendingSubscriptions = new Map();
    this.nextCommandId = 2;
    this.socket = null;
    this.stopped = true;
    this.retryCount = 0;
    this.reconnectTimer = null;
    this.rotationTimer = null;
    this.handshakeTimer = null;
    this.activityTimer = null;
    this.lastMessageAt = null;
    this.state = "stopped";
  }

  _setState(state, details = {}) {
    this.state = state;
    try { this.onState({ state, retryCount: this.retryCount, lastMessageAt: this.lastMessageAt, ...details }); }
    catch { /* Observability callbacks must not break the stream. */ }
  }

  _send(command) {
    if (!this.socket || this.socket.readyState !== 1) return false;
    this.socket.send(JSON.stringify(command));
    return true;
  }

  start(initialChannels = ["public:market-stats-all"]) {
    if (!this.stopped) return;
    // Validate the initial channel set before changing lifecycle state.
    this.addChannels(initialChannels);
    this.stopped = false;
    this._connect();
  }

  addChannels(channels) {
    const incoming = [...new Set(channels || [])];
    for (const channel of incoming) {
      if (typeof channel !== "string" || !channel.startsWith("public:")) {
        throw new Error("Only public Nobitex channels may be subscribed");
      }
    }
    const additions = incoming.filter(channel => !this.channels.has(channel));
    if (this.channels.size + additions.length > this.maxChannels) {
      throw new RangeError(`Channel cap exceeded: ${this.maxChannels}`);
    }
    for (const channel of additions) this.channels.add(channel);
    if (this.state === "connected") this._subscribe(additions);
  }

  _connect() {
    if (this.stopped) return;
    this._setState("connecting");
    let socket;
    try {
      socket = this.webSocketFactory(this.url);
    } catch (error) {
      this._handleFailure(error);
      return;
    }
    this.socket = socket;
    socket.addEventListener("open", () => {
      if (this.stopped || socket !== this.socket) return;
      this.retryCount = 0;
      this._send(connectCommand(1));
      this._setState("handshaking");
      this._clearTimer("handshakeTimer");
      this.handshakeTimer = this.timers.setTimeout(() => {
        if (socket === this.socket && this.state === "handshaking") {
          this._handleFailure(new Error("Centrifugo connect handshake timed out"));
        }
      }, this.handshakeTimeoutMs);
    });
    socket.addEventListener("message", event => {
      if (this.stopped || socket !== this.socket) return;
      this.lastMessageAt = Date.now();
      try { this.onActivity({ lastMessageAt: this.lastMessageAt }); }
      catch { /* Activity observers must not break the stream. */ }
      this._clearTimer("activityTimer");
      this.activityTimer = this.timers.setTimeout(() => {
        if (socket === this.socket && !this.stopped) {
          this._handleFailure(new Error("Centrifugo heartbeat timed out"));
        }
      }, this.heartbeatTimeoutMs);
      try {
        const frames = decodeCentrifugoFrames(String(event.data));
        for (const frame of frames) this._handleFrame(frame);
      } catch (error) {
        this._handleFailure(error);
      }
    });
    socket.addEventListener("error", event => {
      if (socket === this.socket) this._handleFailure(new Error(event?.message || "WebSocket error"));
    });
    socket.addEventListener("close", event => {
      if (socket !== this.socket) return;
      this.socket = null;
      this.subscribed.clear();
      this.pendingSubscriptions.clear();
      this._clearTimer("rotationTimer");
      this._clearTimer("handshakeTimer");
      this._clearTimer("activityTimer");
      this._setState("disconnected", { closeCode: event?.code ?? null });
      this._scheduleReconnect();
    });
  }

  _handleFrame(frame) {
    if (Object.keys(frame).length === 0) {
      // Nobitex documents an empty JSON object as the ping; echo the same frame.
      this._send({});
      return;
    }
    if (frame.error) {
      throw new Error(`Centrifugo server error: ${JSON.stringify(frame.error)}`);
    }
    if (frame.id === 1 && frame.connect) {
      this._clearTimer("handshakeTimer");
      this._setState("connected", { serverClientId: frame.connect.client ?? null });
      this._subscribe([...this.channels]);
      this._clearTimer("rotationTimer");
      this.rotationTimer = this.timers.setTimeout(() => this.rotate(), this.rotateAfterMs);
      return;
    }
    if (Number.isSafeInteger(frame.id) && frame.subscribe) {
      const channel = this.pendingSubscriptions.get(frame.id);
      if (channel) {
        this.pendingSubscriptions.delete(frame.id);
        this.subscribed.add(channel);
      }
      return;
    }
    const publication = extractPublication(frame);
    if (publication) {
      const key = publicationDeduplicationKey(publication);
      if (this.deduper.seen(key)) return;
      try {
        const result = this.onPublication(publication);
        if (result && typeof result.then === "function") {
          result.catch(error => this._reportError(error));
        }
      } catch (error) {
        this._reportError(error);
      }
    }
  }

  _subscribe(channels) {
    for (const channel of channels) {
      if (this.subscribed.has(channel) ||
          [...this.pendingSubscriptions.values()].includes(channel)) continue;
      const id = this.nextCommandId++;
      this.pendingSubscriptions.set(id, channel);
      this._send(subscribeCommand(channel, id));
    }
  }

  _reportError(error) {
    try { this.onError(error instanceof Error ? error : new Error(String(error))); }
    catch { /* Ignore observer failures. */ }
  }

  _handleFailure(error) {
    this._reportError(error);
    if (this.socket && this.socket.readyState < 2) {
      try { this.socket.close(1011, "stream protocol failure"); } catch { /* ignored */ }
    } else {
      this._scheduleReconnect();
    }
  }

  _scheduleReconnect() {
    if (this.stopped || this.reconnectTimer !== null) return;
    this.retryCount += 1;
    const base = Math.min(this.reconnectMaxMs, this.reconnectBaseMs * (2 ** Math.min(this.retryCount - 1, 10)));
    const delay = Math.max(0, Math.round(base * (0.8 + this.random() * 0.4)));
    this._setState("reconnecting", { reconnectInMs: delay });
    this.reconnectTimer = this.timers.setTimeout(() => {
      this.reconnectTimer = null;
      this._connect();
    }, delay);
  }

  _clearTimer(name) {
    if (this[name] !== null) {
      this.timers.clearTimeout(this[name]);
      this[name] = null;
    }
  }

  rotate() {
    if (this.stopped || !this.socket) return;
    this._setState("rotating");
    this.socket.close(1000, "scheduled connection rotation");
  }

  stop() {
    this.stopped = true;
    this._clearTimer("reconnectTimer");
    this._clearTimer("rotationTimer");
    this._clearTimer("handshakeTimer");
    this._clearTimer("activityTimer");
    const socket = this.socket;
    this.socket = null;
    this.subscribed.clear();
    this.pendingSubscriptions.clear();
    if (socket && socket.readyState < 2) {
      try { socket.close(1000, "stream stopped"); } catch { /* ignored */ }
    }
    this._setState("stopped");
  }
}
