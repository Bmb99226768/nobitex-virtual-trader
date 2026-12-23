import {
  buildSubscriptionPlan, parseCandle, parseMarketStatsAll, parseTrade, toStreamMarketKey,
} from "./centrifugo_protocol.js";

const TRADE_RETENTION_MS = 10 * 60 * 1000;
const ALERT_COOLDOWN_MS = 3 * 60 * 1000;
const POSITION_CHECK_INTERVAL_MS = 5 * 1000;
const WATCH_RECHECK_INTERVAL_MS = 15 * 1000;

function channelSymbol(channel, prefix) {
  if (typeof channel !== "string" || !channel.startsWith(prefix)) return null;
  return channel.slice(prefix.length);
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function windowReturn(trades, nowMs, windowMs) {
  const selected = trades.filter(item => item.timestampMs >= nowMs - windowMs);
  if (selected.length < 2) return null;
  const elapsed = nowMs - selected[0].timestampMs;
  if (elapsed < windowMs * 0.5) return null;
  const start = selected[0].priceToman;
  const end = selected[selected.length - 1].priceToman;
  return start > 0 ? (end / start - 1) * 100 : null;
}

/**
 * Converts public trade/candle publications into early WATCH events.
 * It never authorizes or submits an order. Entry remains the Python engine's job.
 */
export class MarketStreamPipeline {
  constructor({
    onChannels = () => {},
    onEvent = () => {},
    maxChannels = 450,
    prioritySymbols = [],
    cursor = "",
    clock = () => Date.now(),
  } = {}) {
    this.onChannels = onChannels;
    this.onEvent = onEvent;
    this.maxChannels = maxChannels;
    this.prioritySymbols = prioritySymbols;
    this.cursor = cursor;
    this.clock = clock;
    this.markets = new Map();
    this.trades = new Map();
    this.dynamicChannels = new Set();
    this.latestCandles = new Map();
    this.lastAlert = new Map();
    this.lastPositionWatch = new Map();
    this.plan = { channels: ["public:market-stats-all"], subscribedSymbols: [], deferredSymbols: [] };
    this.counters = { statsSnapshots: 0, trades: 0, candles: 0, malformed: 0, watchEvents: 0, positionWatchEvents: 0 };
  }

  setPrioritySymbols(symbols = []) {
    const next = [...new Set((symbols || [])
      .map(value => String(value || "").toUpperCase())
      .filter(value => /^[A-Z0-9]+IRT$/.test(value)))];
    this.prioritySymbols = next;
    const subscriptionMarkets = [...this.markets.values()];
    for (const symbol of this.prioritySymbols) {
      if (!subscriptionMarkets.some(item => item.symbol === symbol)) {
        subscriptionMarkets.push({ symbol, eligible: true });
      } else {
        for (const item of subscriptionMarkets) {
          if (item.symbol === symbol) item.eligible = true;
        }
      }
    }
    this.plan = buildSubscriptionPlan(subscriptionMarkets, {
      maxChannels: this.maxChannels,
      prioritySymbols: this.prioritySymbols,
      cursor: this.cursor,
    });
    this.onChannels(this.plan.channels, this.plan);
    return [...this.prioritySymbols];
  }

  handlePublication(publication, nowMs = this.clock()) {
    const channel = publication?.channel;
    if (channel === "public:market-stats-all") {
      const markets = parseMarketStatsAll(publication.data);
      this.markets = new Map(markets.filter(item => item.eligible).map(item => [item.symbol, item]));
      const subscriptionMarkets = markets.map(item =>
        this.prioritySymbols.includes(item.symbol) ? { ...item, eligible: true } : item
      );
      for (const symbol of this.prioritySymbols) {
        if (!subscriptionMarkets.some(item => item.symbol === symbol)) {
          subscriptionMarkets.push({ symbol, eligible: true });
        }
      }
      this.plan = buildSubscriptionPlan(subscriptionMarkets, {
        maxChannels: this.maxChannels,
        prioritySymbols: this.prioritySymbols,
        cursor: this.cursor,
      });
      this.counters.statsSnapshots += 1;
      this.onChannels(this.plan.channels, this.plan);
      this.onEvent({
        type: "market_universe",
        timestampMs: nowMs,
        eligibleMarketCount: this.markets.size,
        subscribedSymbolCount: this.plan.subscribedSymbols.length,
        deferredSymbols: this.plan.deferredSymbols,
        entry_authorized: false,
      });
      return { type: "market_universe", eligibleMarketCount: this.markets.size, plan: this.plan };
    }

    const tradeSymbol = channelSymbol(channel, "public:trades-");
    if (tradeSymbol) {
      let trade;
      try {
        trade = parseTrade(publication.data, tradeSymbol);
      } catch (error) {
        this.counters.malformed += 1;
        return {
          type: "ignored_malformed_trade",
          symbol: tradeSymbol,
          reason: String(error?.message || error).slice(0, 160),
        };
      }
      if (!this.markets.has(trade.symbol)) return { type: "ignored_ineligible_trade", symbol: trade.symbol };
      if (trade.timestampMs > nowMs + 30_000 || trade.timestampMs < nowMs - 120_000) {
        return { type: "ignored_stale_trade", symbol: trade.symbol };
      }
      this.counters.trades += 1;
      const rows = this.trades.get(trade.symbol) || [];
      rows.push(trade);
      rows.sort((a, b) => a.timestampMs - b.timestampMs);
      const retained = rows.filter(item => item.timestampMs >= nowMs - TRADE_RETENTION_MS);
      this.trades.set(trade.symbol, retained);
      return this._evaluateTradeWindow(trade.symbol, retained, nowMs);
    }

    const candlePrefix = "public:candle-";
    if (typeof channel === "string" && channel.startsWith(candlePrefix)) {
      const suffix = channel.slice(candlePrefix.length);
      const split = suffix.lastIndexOf("-");
      if (split < 1) return null;
      const symbol = suffix.slice(0, split);
      const resolution = suffix.slice(split + 1);
      const candle = parseCandle(publication.data, symbol, resolution);
      if (!this.markets.has(candle.symbol)) return { type: "ignored_ineligible_candle", symbol: candle.symbol };
      if (candle.time * 1000 > nowMs + 30_000 || candle.time * 1000 < nowMs - 10 * 60_000) {
        return { type: "ignored_stale_candle", symbol: candle.symbol };
      }
      const previousCandle = this.latestCandles.get(candle.symbol);
      if (previousCandle && candle.time < previousCandle.time) {
        return { type: "ignored_out_of_order_candle", symbol: candle.symbol };
      }
      this.counters.candles += 1;
      this.latestCandles.set(candle.symbol, candle);
      const event = { type: "candle_update", ...candle, receivedAtMs: nowMs, entry_authorized: false };
      this.onEvent(event);
      return event;
    }
    return null;
  }

  _evaluateTradeWindow(symbol, trades, nowMs) {
    if (this.prioritySymbols.includes(symbol)) {
      const previous = this.lastPositionWatch.get(symbol) || 0;
      if (nowMs - previous >= POSITION_CHECK_INTERVAL_MS) {
        this.lastPositionWatch.set(symbol, nowMs);
        this.counters.positionWatchEvents += 1;
        const positionEvent = {
          type: "position_watch",
          stage: "position_tick",
          symbol,
          timestampMs: nowMs,
          lastPriceToman: trades[trades.length - 1].priceToman,
          entry_authorized: false,
          reason: "معامله زنده برای پایش حد ضرر و خروج موقعیت باز",
        };
        this.onEvent(positionEvent);
      }
    }
    const r60 = windowReturn(trades, nowMs, 60_000);
    const r180 = windowReturn(trades, nowMs, 180_000);
    const r300 = windowReturn(trades, nowMs, 300_000);
    const recent = trades.filter(item => item.timestampMs >= nowMs - 60_000);
    const previousBuckets = [];
    for (let bucket = 1; bucket <= 5; bucket += 1) {
      const start = nowMs - (bucket + 1) * 60_000;
      const end = nowMs - bucket * 60_000;
      const quote = trades
        .filter(item => item.timestampMs >= start && item.timestampMs < end)
        .reduce((sum, item) => sum + item.priceToman * item.volume, 0);
      if (quote > 0) previousBuckets.push(quote);
    }
    const currentQuote = recent.reduce((sum, item) => sum + item.priceToman * item.volume, 0);
    const baseline = median(previousBuckets);
    const relativeVolume1m = baseline && baseline > 0 ? currentQuote / baseline : null;
    const totalQuote = recent.reduce((sum, item) => sum + item.priceToman * item.volume, 0);
    const buyQuote = recent.filter(item => item.side === "buy")
      .reduce((sum, item) => sum + item.priceToman * item.volume, 0);
    const buyShare1m = totalQuote > 0 ? buyQuote / totalQuote : null;

    const priceImpulse = (r60 !== null && r60 >= 0.8) ||
      (r180 !== null && r180 >= 1.5) || (r300 !== null && r300 >= 2.2);
    const volumeEvidence = (relativeVolume1m !== null && relativeVolume1m >= 1.8) ||
      recent.length >= 8;
    const demandEvidence = buyShare1m !== null && buyShare1m >= 0.52;
    const shock = (r60 !== null && r60 >= 1.5) || (r180 !== null && r180 >= 2.5);
    const stage = shock ? "surge_watch" :
      (priceImpulse && volumeEvidence && demandEvidence ? "early_watch" : null);
    if (!stage) return { type: "trade_observed", symbol };

    const prior = this.lastAlert.get(symbol);
    const strongestReturn = Math.max(r60 ?? -Infinity, r180 ?? -Infinity, r300 ?? -Infinity);
    const lastAlertAt = prior?.lastAlertAt ?? prior?.timestampMs ?? 0;
    const lastEvaluationAt = prior?.lastEvaluationAt ?? prior?.timestampMs ?? 0;
    const stronger = !prior || strongestReturn >= prior.strongestReturn + 0.8;
    const recheckDue = Boolean(prior && nowMs - lastEvaluationAt >= WATCH_RECHECK_INTERVAL_MS);
    const cooldownExpired = !prior || nowMs - lastAlertAt >= ALERT_COOLDOWN_MS;
    if (prior && !stronger && !recheckDue && !cooldownExpired) {
      return { type: "watch_suppressed_cooldown", symbol, stage };
    }
    const event = {
      type: "market_watch",
      stage,
      symbol,
      timestampMs: nowMs,
      recheck: Boolean(prior && !stronger && !cooldownExpired),
      lastPriceToman: trades[trades.length - 1].priceToman,
      returnsPercent: {
        "1m": r60 === null ? null : Number(r60.toFixed(3)),
        "3m": r180 === null ? null : Number(r180.toFixed(3)),
        "5m": r300 === null ? null : Number(r300.toFixed(3)),
      },
      relativeVolume1m: relativeVolume1m === null ? null : Number(relativeVolume1m.toFixed(3)),
      buyShare1m: buyShare1m === null ? null : Number(buyShare1m.toFixed(3)),
      tradesLastMinute: recent.length,
      entry_authorized: false,
      reason: stage === "surge_watch"
        ? "جهش سریع قیمت در معاملات زنده؛ فقط زیر نظر، بدون مجوز خرید"
        : "شتاب قیمت همراه با افزایش فعالیت معاملات و غلبه نسبی خرید؛ نیازمند تأیید موتور اصلی",
    };
    this._subscribeCandidateCandle(symbol);
    this.lastAlert.set(symbol, {
      lastAlertAt: stronger || cooldownExpired ? nowMs : lastAlertAt,
      strongestReturn: Math.max(prior?.strongestReturn ?? -Infinity, strongestReturn),
      lastEvaluationAt: nowMs,
    });
    this.counters.watchEvents += 1;
    this.onEvent(event);
    return event;
  }

  _subscribeCandidateCandle(symbol) {
    const channel = `public:candle-${toStreamMarketKey(symbol)}-5`;
    if (this.dynamicChannels.has(channel)) return;
    if (this.plan.channels.length + this.dynamicChannels.size >= this.maxChannels) return;
    this.dynamicChannels.add(channel);
    this.onChannels([channel], {
      ...this.plan,
      channels: [...this.plan.channels, ...this.dynamicChannels],
      dynamic: true,
    });
  }

  snapshot() {
    return {
      eligibleMarketCount: this.markets.size,
      trackedOpenPositionCount: this.prioritySymbols.length,
      subscribedSymbolCount: this.plan.subscribedSymbols.length,
      deferredSymbols: [...this.plan.deferredSymbols],
      channels: [...this.plan.channels, ...this.dynamicChannels],
      dynamicCandleChannels: this.dynamicChannels.size,
      latestCandleCount: this.latestCandles.size,
      counters: { ...this.counters },
      entry_authorized: false,
    };
  }
}
