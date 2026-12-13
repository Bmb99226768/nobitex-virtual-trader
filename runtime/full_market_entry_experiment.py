"""Read-only full-universe entry-quality experiment.

Fetches every currently eligible Nobitex IRT market, evaluates the experimental
analysis/entry gates, and runs paper execution only in an ephemeral in-memory
broker. It never reads/writes Cloudflare state and never sends notifications.
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter

from market_data.nobitex_public import NobitexPublicMarketData
from runtime.scan_cycle import run_scan_cycle
from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle


def main():
    batch_size = int(os.getenv("SCAN_BATCH_SIZE", "200"))
    delay = float(os.getenv("NOBITEX_REQUEST_DELAY_SECONDS", "0.75"))
    timestamp = int(time.time())

    scan_started = time.monotonic()
    scan = run_scan_cycle(
        NobitexPublicMarketData(),
        last_scanned_symbol=None,
        open_positions=(),
        wave_states={},
        now=timestamp,
        batch_size=batch_size,
        request_delay_seconds=delay,
    )

    scan_elapsed = round(time.monotonic() - scan_started, 2)

    # This broker exists only in this process. No state bridge or messaging.
    broker = PaperBroker()
    execution = execute_paper_cycle(
        broker, scan, timestamp=timestamp, config=PaperExecutionConfig()
    )

    actions_by_symbol = {}
    for action in execution.get("actions", []):
        actions_by_symbol.setdefault(action.get("symbol"), []).append(action)

    markets = []
    ordinary_counts = Counter()
    explosive_counts = Counter()
    analysis_counts = Counter()
    for row in scan.get("results", []):
        ordinary = row.get("ordinary_opportunity") or {}
        explosive = row.get("explosive_opportunity") or {}
        analysis = row.get("analysis") or {}
        ordinary_counts[ordinary.get("stage", "missing")] += 1
        explosive_counts[explosive.get("stage", "missing")] += 1
        analysis_counts[analysis.get("status", "missing")] += 1
        markets.append({
            "symbol": row.get("symbol"),
            "price_toman": row.get("price_toman"),
            "day_change_percent": row.get("day_change_percent"),
            "analysis_status": analysis.get("status"),
            "ordinary_stage": ordinary.get("stage"),
            "ordinary_score": ordinary.get("score"),
            "ordinary_reasons": ordinary.get("reasons", []),
            "ordinary_blocks": ordinary.get("blocks", []),
            "explosive_stage": explosive.get("stage"),
            "setup_stage": (analysis.get("setup") or {}).get("stage"),
            "entry_actions": actions_by_symbol.get(row.get("symbol"), []),
        })

    report = {
        "mode": "read_only_full_market_entry_quality_experiment",
        "timestamp_utc": timestamp,
        "trading_enabled": False,
        "real_orders_possible": False,
        "cloudflare_state_read": False,
        "cloudflare_state_written": False,
        "bale_messages_sent": False,
        "paper_broker_persistence": False,
        "initial_virtual_cash_toman": "5000000",
        "max_open_paper_positions": 3,
        "request_delay_seconds": delay,
        "scan": {
            key: scan.get(key) for key in (
                "eligible_market_count", "selected_market_count",
                "scanned_market_count", "failed_market_count",
                "request_count", "last_scanned_symbol",
            )
        },
        "scan_elapsed_seconds": scan_elapsed,
        "ordinary_stage_counts": dict(ordinary_counts),
        "explosive_stage_counts": dict(explosive_counts),
        "analysis_status_counts": dict(analysis_counts),
        "scan_failures": scan.get("failures", []),
        "paper_execution": {
            "actions": execution.get("actions", []),
            "errors": execution.get("errors", []),
            "paper_orders_executed": execution.get("paper_orders_executed", 0),
            "open_positions": len(broker.positions),
            "cash_toman": str(broker.cash),
            "positions": broker.snapshot().get("positions", {}),
        },
        "markets": markets,
    }
    output = "full_market_entry_experiment.json"
    with open(output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)

    print("FULL_MARKET_EXPERIMENT_SUMMARY")
    print(json.dumps({k: v for k, v in report.items() if k != "markets"},
                     ensure_ascii=False, indent=2))
    print("PER_MARKET_RESULTS")
    for item in markets:
        print(json.dumps(item, ensure_ascii=False))
    print(f"REPORT_FILE={output}")

    if scan.get("scanned_market_count", 0) == 0:
        raise SystemExit("No markets were scanned; experiment is invalid.")
    if scan.get("selected_market_count", 0) != scan.get("eligible_market_count", -1):
        raise SystemExit("The run did not cover the complete eligible market universe.")


if __name__ == "__main__":
    main()
