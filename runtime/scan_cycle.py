"""Bounded, deterministic scan cycle for Nobitex RLS spot markets.

This layer joins public market data, the existing analysis engines and stateful
wave classification. It deliberately does not execute paper orders yet: risk
and fee assumptions must be finalized before the broker is allowed to mutate.
"""
from __future__ import annotations

import time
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
    scan_all_markets: bool = False,
    request_delay_seconds: float = 0.75,
    sleep: Callable[[float], None] = time.sleep,
    analysis_fn=analyze_market_snapshot,
    wave_classifier=classify_wave_alert,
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
    timestamp = int(time.time() if now is None else now)
    states = {str(k).upper(): dict(v) for k, v in (wave_states or {}).items()}
    markets = client.get_toman_markets()
    # The production runner must inspect the entire live eligible universe.
    # Keep bounded rotation available to callers that explicitly request it.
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

    def request(call, *args, **kwargs):
        nonlocal request_count
        if request_count and request_delay_seconds:
            sleep(request_delay_seconds)
        request_count += 1
        return call(*args, **kwargs)

    for market in selected:
        symbol = market.symbol
        try:
            candles_5m = request(client.get_candles, symbol, "5", count=250)
            candles_1h = request(client.get_candles, symbol, "60", count=100)
            candles_4h = request(client.get_candles, symbol, "240", count=100)
            book = request(client.get_order_book, symbol)
            analysis = analysis_fn(
                candles_5m=candles_5m,
                candles_1h=candles_1h,
                candles_4h=candles_4h,
                live_price=market.price_toman,
                order_book=book,
                day_change_percent=market.day_change_percent,
                symbol=symbol,
            )
            book_summary = _book_for_strategy(book)
            ordinary = score_opportunity(
                symbol=symbol,
                price_toman=market.price_toman,
                day_change_percent=market.day_change_percent,
                analysis=analysis,
                order_book=book_summary,
            )
            wave_result = wave_classifier(
                symbol,
                analysis,
                states.get(symbol),
                now=timestamp,
            )
            states[symbol] = wave_result["state"]
            if wave_result.get("alert"):
                alerts.append({
                    "symbol": symbol,
                    "type": wave_result["alert"].get("type"),
                    "message": wave_result["alert"].get("message"),
                })
            results.append({
                "symbol": symbol,
                "price_toman": _decimal_text(market.price_toman),
                "day_change_percent": _decimal_text(market.day_change_percent),
                "analysis_status": analysis.get("status"),
                "ordinary_opportunity": ordinary,
                "explosive_opportunity": analysis.get("explosive_opportunity", {}),
                "wave_state": states[symbol],
                "analysis": analysis,
                # Keep the exact public snapshot for paper fills and exits.
                "order_book": book_summary,
            })
            if symbol not in priority_set and not rotation_blocked:
                successful_cursor = symbol
        except Exception as exc:
            if symbol not in priority_set:
                rotation_blocked = True
            failures.append({
                "symbol": symbol,
                "error_type": type(exc).__name__,
                "message": str(exc)[:240],
            })

    return {
        "timestamp": timestamp,
        "eligible_market_count": len(markets),
        "selected_market_count": len(selected),
        "scanned_market_count": len(results),
        "failed_market_count": len(failures),
        "request_count": request_count + 1,  # include the market-stats request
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
