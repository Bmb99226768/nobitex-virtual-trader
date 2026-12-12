"""Live, read-only smoke test for Nobitex historical page pagination.

This test intentionally targets one liquid IRT market and never writes to D1.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from market_data.nobitex_public import NobitexPublicMarketData
from research.nobitex_history import download_history


def main() -> None:
    symbol = "BTCIRT"
    resolution = "5"
    target_count = 1200
    page_size = 500
    end_timestamp = int(time.time())
    client = NobitexPublicMarketData()

    def fetch_page(request_symbol, request_resolution, count, to_timestamp, page):
        return client.get_candles(
            request_symbol,
            request_resolution,
            count,
            to_timestamp=to_timestamp,
            page=page,
        )

    dataset = download_history(
        symbol,
        resolution,
        target_count,
        fetch_page=fetch_page,
        page_size=page_size,
        end_timestamp=end_timestamp,
        max_pages=5,
    )
    result = {
        "source": "Nobitex public market API",
        "symbol": symbol,
        "resolution": "5m",
        "requested_candles": target_count,
        "received_candles": len(dataset.candles),
        "pages_fetched": dataset.pages_fetched,
        "complete": dataset.complete,
        "missing_intervals": list(dataset.missing_intervals),
        "termination_reason": dataset.termination_reason,
        "page_diagnostics": list(dataset.page_diagnostics),
        "first_timestamp": dataset.candles[0]["time"] if dataset.candles else None,
        "last_timestamp": dataset.candles[-1]["time"] if dataset.candles else None,
        "real_orders_submitted": 0,
        "archive_writes": 0,
    }
    Path("pagination-smoke-test.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))

    data_pages = [item for item in dataset.page_diagnostics if item["result"] == "data"]
    if len(dataset.candles) != target_count or dataset.pages_fetched < 3:
        raise SystemExit("Pagination smoke test failed: 1,200 candles across at least 3 pages were not received.")
    if len(data_pages) < 3 or any(item["new_unique_count"] <= 0 for item in data_pages):
        raise SystemExit("Pagination smoke test failed: one or more pages made no unique progress.")


if __name__ == "__main__":
    main()
