"""Bounded, deterministic scan cycle for Nobitex RLS spot markets.

This layer joins public market data, the existing analysis engines and stateful
wave classification. It deliberately does not execute paper orders yet: risk
and fee assumptions must be finalized before the broker is allowed to mutate.
"""
from __future__ import annotations

import time
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from typing import Callable

from market_data.nobitex_public import MarketDataError
from runtime.market_rotation import select_rotating_batch
from virtual_trader.analysis_service import analyze_market_snapshot
from virtual_trader.strategy import score_opportunity
from virtual_trader.wave_alerts import classify_wave_alert


def _book_for_strategy(book) -> dict:
    spread = getattr(book, "spread_percent", None)
    bids = getattr(book, "bids", ())
    asks = getattr(book, "asks", ())
    return {
        "spread_percent": float(spread) if spread is not None else None,
        "bids": [
            {"price_toman": str(level.price_toman), "quantity": str(level.quantity)}
            for level in bids
        ],
        "asks": [
            {"price_toman": str(level.price_toman), "quantity": str(level.quantity)}
            for level in asks
        ],
    }


def _decimal_text(value) -> str:
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def run_scan_cycle(
    client,
    *,
    last_scanned_symbol: str | None = None,
    open_positions=(),
    wave_states: dict | None = None,
    now: int | None = None,
    batch_size: int = 162,
    request_delay_seconds: float = 0.75,
    max_concurrency: int = 1,
    sleep: Callable[[float], None] = time.sleep,
    analysis_fn=analyze_market_snapshot,
    wave_classifier=classify_wave_alert,
    scan_all_markets: bool = False,
) -> dict:
    """Scan one fair batch; open positions are always placed at the front.

    Each market uses closed 5m/1h/4h candles and a fresh public order book.
    Failed markets are reported individually, while the cycle continues.
    The returned wave states and cursor are designed to be saved atomically
    alongside the paper broker snapshot by the persistence layer.
    """
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if request_delay_seconds < 0:
        raise ValueError("request_delay_seconds cannot be negative")
    if not isinstance(max_concurrency, int) or isinstance(max_concurrency, bool) or max_concurrency < 1:
        raise ValueError("max_concurrency must be a positive integer")
    timestamp = int(time.time() if now is None else now)
    states = {str(k).upper(): dict(v) for k, v in (wave_states or {}).items()}
    request_metrics = {}
    symbol_timings = []
    stats_started = time.perf_counter()
    markets = client.get_toman_markets()
    stats_elapsed_ms = (time.perf_counter() - stats_started) * 1000
    request_metrics["get_toman_markets"] = {
        "count": 1, "total_ms": round(stats_elapsed_ms, 2),
        "max_ms": round(stats_elapsed_ms, 2),
    }
    effective_batch_size = max(batch_size, len(markets)) if scan_all_markets else batch_size
    selected, next_cursor = select_rotating_batch(
        markets,
        last_scanned_symbol=last_scanned_symbol,
        priority_symbols=open_positions,
        batch_size=effective_batch_size,
    )

    results, alerts, failures = [], [], []
    priority_set = {str(symbol).upper() for symbol in open_positions}
    successful_cursor = last_scanned_symbol
    rotation_blocked = False
    request_count = 0
    request_lock = threading.Lock()
    metrics_lock = threading.Lock()
    next_request_at = 0.0

    def request(call, *args, **kwargs):
        nonlocal request_count, next_request_at
        # Keep a single global start-rate limit while allowing network waits
        # for different symbols to overlap in a bounded thread pool.
        with request_lock:
            now_monotonic = time.monotonic()
            wait_seconds = max(0.0, next_request_at - now_monotonic)
            if wait_seconds:
                sleep(wait_seconds)
            request_count += 1
            next_request_at = time.monotonic() + request_delay_seconds

        endpoint = getattr(call, "__name__", "unknown")
        started = time.perf_counter()
        try:
            return call(*args, **kwargs)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            with metrics_lock:
                metric = request_metrics.setdefault(
                    endpoint, {"count": 0, "total_ms": 0.0, "max_ms": 0.0}
                )
                metric["count"] += 1
                metric["total_ms"] += elapsed_ms
                metric["max_ms"] = max(metric["max_ms"], elapsed_ms)

    def fetch_market(market):
        symbol = market.symbol
        symbol_started = time.perf_counter()
        try:
            candles_5m = request(client.get_candles, symbol, "5", count=250)
            candles_1h = request(client.get_candles, symbol, "60", count=100)
            candles_4h = request(client.get_candles, symbol, "240", count=100)
            try:
                candles_1d = request(client.get_candles, symbol, "D", count=10)
            except Exception as daily_error:
                # Daily data is required only by the independent swing engine;
                # its outage must not suppress the intraday/explosive analysis.
                candles_1d = ()
                print(f"SWING_DAILY_DATA_UNAVAILABLE {symbol} {type(daily_error).__name__}", flush=True)
            book = request(client.get_order_book, symbol)
            return {
                "market": market,
                "candles_5m": candles_5m,
                "candles_1h": candles_1h,
                "candles_4h": candles_4h,
                "candles_1d": candles_1d,
                "book": book,
                "elapsed_ms": round((time.perf_counter() - symbol_started) * 1000, 2),
                "status": "ok",
            }
        except Exception as exc:
            return {
                "market": market,
                "error": exc,
                "elapsed_ms": round((time.perf_counter() - symbol_started) * 1000, 2),
                "status": "failed",
            }

    def process_market_snapshot(snapshot, completed_count):
        nonlocal successful_cursor, rotation_blocked
        market = snapshot["market"]
        symbol = market.symbol
        if snapshot["status"] == "failed":
            symbol_timings.append({
                "symbol": symbol,
                "elapsed_ms": snapshot["elapsed_ms"],
                "status": "failed",
            })
            if symbol not in priority_set:
                rotation_blocked = True
            exc = snapshot["error"]
            failures.append({
                "symbol": symbol,
                "error_type": type(exc).__name__,
                "message": str(exc)[:240],
            })
        else:
            try:
                candles_5m = snapshot["candles_5m"]
                candles_1h = snapshot["candles_1h"]
                candles_4h = snapshot["candles_4h"]
                candles_1d = snapshot["candles_1d"]
                book = snapshot["book"]
                # Prefer the freshly timestamp-validated order-book last trade.
                book_price = (book.get("last_trade_price_toman") if isinstance(book, dict)
                              else getattr(book, "last_trade_price_toman", None))
                live_price = book_price if book_price is not None else market.price_toman
                price_source = "order_book_last_trade" if book_price is not None else "market_stats_fallback"
                analysis = analysis_fn(
                    candles_5m=candles_5m,
                    candles_1h=candles_1h,
                    candles_4h=candles_4h,
                    candles_1d=candles_1d,
                    live_price=live_price,
                    order_book=book,
                    day_change_percent=market.day_change_percent,
                    symbol=symbol,
                )
                book_summary = _book_for_strategy(book)
                ordinary = score_opportunity(
                    symbol=symbol,
                    price_toman=live_price,
                    day_change_percent=market.day_change_percent,
                    analysis=analysis,
                    order_book=book_summary,
                )
                previous_wave_state = states.get(symbol)
                wave_result = wave_classifier(
                    symbol,
                    analysis,
                    previous_wave_state,
                    now=timestamp,
                )
                next_wave_state = dict(wave_result["state"] or {})
                if wave_result.get("alert"):
                    alerts.append({
                        "symbol": symbol,
                        "type": wave_result["alert"].get("type"),
                        "message": wave_result["alert"].get("message"),
                    })
                else:
                    setup_stage = str((analysis.get("setup") or {}).get("stage") or "")
                    explosive_stage = str((analysis.get("explosive_opportunity") or {}).get("stage") or "")
                    swing_stage = str((analysis.get("swing_opportunity") or {}).get("stage") or "")
                    candidate = (
                        setup_stage == "momentum_alert"
                        or swing_stage == "swing_entry_candidate"
                        or (
                            explosive_stage == "explosive_entry_candidate"
                            and setup_stage != "not_ready"
                        )
                    )
                    last_candidate_alert = next_wave_state.get("last_candidate_alert_time")
                    if candidate and (
                        last_candidate_alert is None
                        or timestamp - int(last_candidate_alert) >= 10800
                    ):
                        fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
                        windows = fast.get("windows") or {}
                        short_text = " | ".join(
                            f"{key} {float(windows[key]):+.2f}٪"
                            for key in ("5m", "10m", "15m", "30m", "60m")
                            if windows.get(key) is not None
                        )
                        alerts.append({
                            "symbol": symbol,
                            "type": "entry_candidate_watch",
                            "message": (
                                f"هشدار بررسی فرصت — ارز: {symbol}\n"
                                f"وضعیت ساختار: {setup_stage or 'نامشخص'} | "
                                f"موتور انفجاری: {explosive_stage or 'نامشخص'} | "
                                f"موتور چندروزه: {swing_stage or 'نامشخص'}\n"
                                f"{short_text}\n"
                                "این فقط هشدار بررسی است؛ تأیید خرید نیست و ممکن است به‌دلیل "
                                "ریسک، نقدشوندگی یا محدودیت تعداد موقعیت‌ها معامله‌ای انجام نشود."
                            ),
                        })
                        next_wave_state["last_candidate_alert_time"] = timestamp
                states[symbol] = next_wave_state
                results.append({
                    "symbol": symbol,
                    "price_toman": _decimal_text(live_price),
                    "price_source": price_source,
                    "day_change_percent": _decimal_text(market.day_change_percent),
                    "analysis_status": analysis.get("status"),
                    "ordinary_opportunity": ordinary,
                    "explosive_opportunity": analysis.get("explosive_opportunity", {}),
                    "swing_opportunity": analysis.get("swing_opportunity", {}),
                    "wave_state": states[symbol],
                    "analysis": analysis,
                    "order_book": book_summary,
                })
                if symbol not in priority_set and not rotation_blocked:
                    successful_cursor = symbol
                symbol_timings.append({
                    "symbol": symbol,
                    "elapsed_ms": snapshot["elapsed_ms"],
                    "status": "ok",
                })

            except Exception as exc:
                symbol_timings.append({
                    "symbol": symbol,
                    "elapsed_ms": snapshot["elapsed_ms"],
                    "status": "failed",
                })
                if symbol not in priority_set:
                    rotation_blocked = True
                failures.append({
                    "symbol": symbol,
                    "error_type": type(exc).__name__,
                    "message": str(exc)[:240],
                })
        if completed_count % 10 == 0 or completed_count == len(selected):
            print(
                f"SCAN_PROGRESS {completed_count}/{len(selected)} "
                f"successful={len(results)} failed={len(failures)} last={symbol}",
                flush=True,
            )

    if max_concurrency == 1:
        for index, snapshot in enumerate(map(fetch_market, selected), start=1):
            process_market_snapshot(snapshot, index)
    else:
        with ThreadPoolExecutor(max_workers=max_concurrency) as executor:
            for index, snapshot in enumerate(executor.map(fetch_market, selected), start=1):
                process_market_snapshot(snapshot, index)

    return {
        "timestamp": timestamp,
        "eligible_market_count": len(markets),
        "selected_market_count": len(selected),
        "scanned_market_count": len(results),
        "failed_market_count": len(failures),
        "request_count": request_count + 1,  # include the market-stats request
        "max_concurrency": max_concurrency,
        "request_metrics": {
            key: {
                "count": value["count"],
                "total_ms": round(value["total_ms"], 2),
                "max_ms": round(value["max_ms"], 2),
                "average_ms": round(value["total_ms"] / value["count"], 2)
                if value["count"] else 0,
            }
            for key, value in request_metrics.items()
        },
        "slowest_symbols": sorted(
            symbol_timings, key=lambda item: item["elapsed_ms"], reverse=True
        )[:10],
        # Advance only through the contiguous successful rotation prefix.
        # Continue scanning after a failure, but leave that symbol for retry.
        # Priority-only scans do not disturb the fair-rotation cursor.
        "last_scanned_symbol": successful_cursor,
        "results": results,
        "alerts": alerts,
        "failures": failures,
        "wave_states": states,
        "order_authorized": False,
        "paper_orders_executed": 0,
    }
