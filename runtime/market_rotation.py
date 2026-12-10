"""Fair, bounded rotation across the eligible Nobitex RLS universe."""
from __future__ import annotations

from bisect import bisect_right


def select_rotating_batch(markets, *, last_scanned_symbol=None,
                          priority_symbols=(), batch_size=8):
    """Select a bounded market batch, prioritizing open positions.

    Markets must already be filtered to eligible IRT/RLS instruments. The
    returned cursor advances only after a market is selected for scanning.
    """
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    by_symbol = {
        str(market.symbol).upper(): market
        for market in markets
        if isinstance(getattr(market, "symbol", None), str)
        and market.symbol.upper().endswith("IRT")
    }
    symbols = sorted(by_symbol)
    if not symbols:
        return [], last_scanned_symbol

    selected = []
    selected_symbols = set()
    for symbol in sorted({str(s).upper() for s in priority_symbols}):
        if symbol in by_symbol and symbol not in selected_symbols:
            selected.append(by_symbol[symbol])
            selected_symbols.add(symbol)
            if len(selected) >= batch_size:
                return selected, last_scanned_symbol

    start = bisect_right(symbols, str(last_scanned_symbol or "").upper())
    rotation = symbols[start:] + symbols[:start]
    next_cursor = last_scanned_symbol
    for symbol in rotation:
        if symbol in selected_symbols:
            continue
        selected.append(by_symbol[symbol])
        selected_symbols.add(symbol)
        next_cursor = symbol
        if len(selected) >= batch_size:
            break
    return selected, next_cursor
