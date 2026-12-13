"""Side-effect-free scan benchmark for the experimental request pacing.

Reads public Nobitex market data only. It does not read or write Cloudflare
state, invoke the paper broker, or send Bale messages.
"""
from __future__ import annotations

import json
import os
import time

from market_data.nobitex_public import NobitexPublicMarketData
from runtime.scan_cycle import run_scan_cycle


def main() -> None:
    batch_size = int(os.environ.get("SCAN_BATCH_SIZE", "162"))
    delay = float(os.environ.get("NOBITEX_REQUEST_DELAY_SECONDS", "0.5"))
    if delay < 0:
        raise ValueError("NOBITEX_REQUEST_DELAY_SECONDS cannot be negative")

    started = time.monotonic()
    scan = run_scan_cycle(
        NobitexPublicMarketData(),
        last_scanned_symbol=None,
        open_positions=(),
        wave_states={},
        batch_size=batch_size,
        request_delay_seconds=delay,
    )
    elapsed = round(time.monotonic() - started, 2)
    result = {
        "mode": "read_only_scan_benchmark",
        "trading_enabled": False,
        "state_read": False,
        "state_written": False,
        "bale_messages_sent": False,
        "eligible_markets": scan["eligible_market_count"],
        "selected_markets": scan["selected_market_count"],
        "scanned_markets": scan["scanned_market_count"],
        "failed_markets": scan["failed_market_count"],
        "request_count": scan["request_count"],
        "request_delay_seconds": delay,
        "elapsed_seconds": elapsed,
        "failures": scan["failures"],
        "cursor_candidate": scan["last_scanned_symbol"],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if scan["scanned_market_count"] == 0:
        raise SystemExit("Benchmark failed: no markets were scanned")


if __name__ == "__main__":
    main()
