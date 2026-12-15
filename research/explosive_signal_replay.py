"""No-lookahead OHLCV diagnostic replay for the explosive watch detector.

This measures whether WATCH signals precede meaningful forward moves. It is
not a trading PnL backtest: historical order-book depth is unavailable, so
explosive entry candidates and executable fills are intentionally not claimed.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Mapping

from virtual_trader.explosive_engine import assess_explosive_entry

MIN_PRICE_TOMAN = 1000.0
MAX_PRICE_TOMAN = 500000.0
SCAN_EVERY_BARS = 3  # 15-minute scan cadence on closed 5-minute candles.


def _closed_rows(raw_rows):
    by_time = {}
    for raw in raw_rows or ():
        if not isinstance(raw, Mapping) or raw.get("is_closed") is False:
            continue
        try:
            row = {key: float(raw[key]) for key in
                   ("time", "open", "high", "low", "close", "volume")}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if any(value != value or abs(value) == float("inf") for value in row.values()):
            continue
        if row["time"] <= 0 or min(row[k] for k in ("open", "high", "low", "close")) <= 0:
            continue
        if row["volume"] < 0 or row["low"] > min(row["open"], row["close"]):
            continue
        if row["high"] < max(row["open"], row["close"]) or row["low"] > row["high"]:
            continue
        by_time[int(row["time"])] = row
    return [by_time[key] for key in sorted(by_time)]


def _forward_outcomes(rows, index):
    """Measure future excursions only after the decision close."""
    entry = rows[index]["close"]
    future_2h = rows[index + 1:index + 25]
    future_6h = rows[index + 1:index + 73]
    if len(future_2h) != 24 or len(future_6h) != 72:
        return None

    def metrics(future):
        mfe = (max(row["high"] for row in future) / entry - 1) * 100
        mae = (min(row["low"] for row in future) / entry - 1) * 100
        close_return = (future[-1]["close"] / entry - 1) * 100
        return mfe, mae, close_return

    mfe_2h, mae_2h, close_2h = metrics(future_2h)
    mfe_6h, mae_6h, close_6h = metrics(future_6h)
    return {
        "mfe_2h": mfe_2h, "mae_2h": mae_2h, "close_return_2h": close_2h,
        "mfe_6h": mfe_6h, "mae_6h": mae_6h, "close_return_6h": close_6h,
        "strong_continuation": mfe_2h >= 5.0 or mfe_6h >= 10.0,
    }


def _mean(values):
    return round(statistics.fmean(values), 3) if values else None


def replay_explosive_watch(markets, *, scan_every_bars=SCAN_EVERY_BARS):
    if not isinstance(scan_every_bars, int) or scan_every_bars < 1:
        raise ValueError("scan_every_bars must be a positive integer")

    stage_counts = Counter()
    watch_outcomes = []
    positive_windows = 0
    detected_positive_windows = 0
    market_reports = []
    total_evaluations = 0

    for raw_symbol, bundle in (markets or {}).items():
        symbol = str(raw_symbol).upper()
        if not symbol.endswith("IRT") or not symbol[:-3].isalnum():
            continue
        frames = (bundle or {}).get("timeframes") or {}
        frame = frames.get("5m") or frames.get("5") or {}
        rows = _closed_rows(frame.get("candles") or [])
        if len(rows) < 145:  # 6h lookback plus 6h forward outcome window.
            continue

        local_stages = Counter()
        local_watch = []
        local_positive = 0
        local_detected = 0
        # The detector receives only the trailing 73 closed candles. Future
        # bars are read afterward solely to label the outcome.
        for index in range(72, len(rows) - 72, scan_every_bars):
            price = rows[index]["close"]
            if not MIN_PRICE_TOMAN < price < MAX_PRICE_TOMAN:
                continue
            window = rows[index - 72:index + 1]
            assessment = assess_explosive_entry(window, order_book=None)
            stage = str(assessment.get("stage", "unknown"))
            outcome = _forward_outcomes(rows, index)
            if outcome is None:
                continue

            total_evaluations += 1
            stage_counts[stage] += 1
            local_stages[stage] += 1
            if outcome["strong_continuation"]:
                positive_windows += 1
                local_positive += 1
                if stage == "watch":
                    detected_positive_windows += 1
                    local_detected += 1
            if stage == "watch":
                watch_outcomes.append(outcome)
                local_watch.append(outcome)

        market_reports.append({
            "symbol": symbol,
            "candles_5m": len(rows),
            "evaluations": sum(local_stages.values()),
            "stage_counts": dict(local_stages),
            "watch_signals": len(local_watch),
            "watch_strong_continuations": sum(
                1 for item in local_watch if item["strong_continuation"]
            ),
            "watch_mean_mfe_2h_percent": _mean([x["mfe_2h"] for x in local_watch]),
            "watch_mean_mfe_6h_percent": _mean([x["mfe_6h"] for x in local_watch]),
            "positive_windows": local_positive,
            "detected_positive_windows": local_detected,
        })

    watch_count = len(watch_outcomes)
    watch_successes = sum(1 for item in watch_outcomes if item["strong_continuation"])
    return {
        "report_type": "explosive_watch_ohlcv_forward_outcome_diagnostic",
        "scan_interval_minutes": scan_every_bars * 5,
        "lookback_hours": 6,
        "forward_horizons_hours": [2, 6],
        "strong_continuation_definition": "future high >= +5% within 2h OR >= +10% within 6h",
        "price_filter_toman_exclusive": [MIN_PRICE_TOMAN, MAX_PRICE_TOMAN],
        "markets_evaluated": len(market_reports),
        "evaluations": total_evaluations,
        "stage_counts": dict(stage_counts),
        "watch_signals": watch_count,
        "watch_precision_percent": round(watch_successes / watch_count * 100, 2) if watch_count else None,
        "watch_false_positive_percent": round((watch_count - watch_successes) / watch_count * 100, 2) if watch_count else None,
        "strong_continuation_windows": positive_windows,
        "detected_strong_continuation_windows": detected_positive_windows,
        "strong_continuation_recall_percent": round(
            detected_positive_windows / positive_windows * 100, 2
        ) if positive_windows else None,
        "watch_mean_mfe_2h_percent": _mean([x["mfe_2h"] for x in watch_outcomes]),
        "watch_mean_mae_2h_percent": _mean([x["mae_2h"] for x in watch_outcomes]),
        "watch_mean_mfe_6h_percent": _mean([x["mfe_6h"] for x in watch_outcomes]),
        "watch_mean_mae_6h_percent": _mean([x["mae_6h"] for x in watch_outcomes]),
        "historical_order_book_available": False,
        "explosive_entry_candidate_validation": False,
        "profitability_backtest": False,
        "real_orders_submitted": 0,
        "limitations": [
            "OHLCV pressure is only a proxy; historical aggressor-side volume is unavailable.",
            "Historical order-book imbalance, spread and executable depth are unavailable.",
            "This diagnostic measures WATCH classification and forward outcomes, not trade PnL.",
            "Overlapping 15-minute evaluation windows are not independent observations.",
        ],
        "markets": market_reports,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("explosive-watch-replay.json"))
    args = parser.parse_args()
    source = json.loads(args.input.read_text(encoding="utf-8"))
    report = replay_explosive_watch(source.get("markets") or {})
    report["source_retrieved_at_utc"] = (source.get("metadata") or {}).get("retrieved_at_utc")
    report["source_market_selection_mode"] = (source.get("metadata") or {}).get("market_selection_mode")
    report["source_market_count"] = len(source.get("markets") or {})
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items()
                      if key not in {"markets", "limitations"}}, ensure_ascii=False, indent=2))
    if report["evaluations"] == 0:
        raise SystemExit("No eligible historical evaluation windows were available.")


if __name__ == "__main__":
    main()
