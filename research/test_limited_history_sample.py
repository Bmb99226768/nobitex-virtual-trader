"""Collect a bounded 15-candidate / 9-market read-only history sample."""
from __future__ import annotations

import json
from pathlib import Path

from research.collect_research_sample import collect_sample


def main() -> None:
    result = collect_sample(
        candidate_limit=15,
        count_per_group=3,
        all_markets=False,
        request_delay=1.0,
        candles_5m=3000,
        candles_1h=500,
        candles_4h=500,
    )
    output = Path("limited-history-sample.json")
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    coverage = {
        symbol: {
            timeframe: {
                "received": len(dataset["candles"]),
                "requested": dataset["requested_count"],
                "pages": dataset["pages_fetched"],
                "complete": dataset["complete"],
                "termination_reason": dataset["termination_reason"],
                "missing_intervals": len(dataset["missing_intervals"]),
            }
            for timeframe, dataset in market["timeframes"].items()
        }
        for symbol, market in result["markets"].items()
    }
    summary = {
        "candidate_markets_requested": 15,
        "markets_downloaded": len(result["markets"]),
        "selected_markets": {
            group: [item["symbol"] for item in rows]
            for group, rows in result["selection"].items()
        },
        "coverage": coverage,
        "candidate_errors": result["candidate_errors"],
        "history_errors": result["history_errors"],
        "archive_enabled": result["archive"]["enabled"],
        "real_orders_submitted": 0,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if len(result["markets"]) == 0:
        raise SystemExit("Limited history sample failed: no market history was downloaded.")


if __name__ == "__main__":
    main()
