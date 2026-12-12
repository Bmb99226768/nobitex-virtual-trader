"""Diagnostic, per-market historical replay under three explicit cost scenarios.

This is NOT a portfolio backtest: symbols are replayed independently. It does
not enforce the shared three-position cap, 2% risk sizing, trailing stops, or
historical order-book depth. No exchange/account/order APIs are used.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from research.backtest import BacktestConfig, replay_symbol
from research.strategy_adapter import build_multitimeframe_signal_fn

INITIAL_CAPITAL_TOMAN = 5_000_000
ALLOCATION_FRACTION = 1 / 3
BASE_FEE_RATE = 0.0025

# Slippage includes half the assumed spread plus additional market impact.
# Spread is also passed to the production entry gate; it is not added twice.
SCENARIOS = (
    {"name": "optimistic", "spread_percent": 0.30, "impact_bps": 5},
    {"name": "normal", "spread_percent": 0.80, "impact_bps": 15},
    {"name": "stress", "spread_percent": 1.50, "impact_bps": 30},
)


def _rows(dataset):
    return list((dataset or {}).get("candles") or [])


def _run_one(symbol, market, scenario):
    frames = market["timeframes"]
    five = _rows(frames.get("5m"))
    hourly = _rows(frames.get("1h"))
    four_hour = _rows(frames.get("4h"))
    spread = scenario["spread_percent"]
    # Adverse execution per side = half assumed spread + additional impact.
    slippage_bps = spread * 50 + scenario["impact_bps"]

    callback = build_multitimeframe_signal_fn(
        candles_1h=hourly,
        candles_4h=four_hour,
        symbol=symbol,
        assumed_spread_percent=spread,
    )
    counts = Counter()

    def tracked_signal(replay_symbol, history, current):
        decision = callback(replay_symbol, history, current)
        counts["decisions"] += 1
        counts["action_" + str(decision.get("action", "hold"))] += 1
        counts["opportunity_" + str(decision.get("opportunity_stage", "unknown"))] += 1
        counts["setup_" + str(decision.get("setup_stage", "unknown"))] += 1
        return decision

    config = BacktestConfig(
        initial_cash=INITIAL_CAPITAL_TOMAN,
        allocation_fraction=ALLOCATION_FRACTION,
        fee_rate=BASE_FEE_RATE,
        slippage_bps=slippage_bps,
    )
    result = replay_symbol(
        symbol, five, signal_fn=tracked_signal, config=config,
    )
    last_day = five[-288:] if len(five) >= 288 else five
    active = sum(float(row.get("volume", 0)) > 0 for row in last_day)
    result.pop("trades", None)
    result.pop("metrics", None)
    return {
        "symbol": symbol,
        "input_candles": len(five),
        "active_5m_candles_last_24h": active,
        "candles_last_24h": len(last_day),
        "signal_counts": dict(counts),
        "metrics": replay_symbol(
            symbol, five,
            signal_fn=callback,
            config=config,
        )["metrics"],
        "cost_assumptions": {
            "fee_each_side_percent": BASE_FEE_RATE * 100,
            "assumed_spread_percent": spread,
            "extra_market_impact_bps_each_side": scenario["impact_bps"],
            "total_adverse_slippage_bps_each_side": slippage_bps,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("diagnostic-backtest.json"))
    args = parser.parse_args()

    source = json.loads(args.input.read_text(encoding="utf-8"))
    markets = source.get("markets") or {}
    report = {
        "report_type": "independent_market_signal_and_cost_sensitivity_diagnostic",
        "source_retrieved_at_utc": (source.get("metadata") or {}).get("retrieved_at_utc"),
        "initial_virtual_capital_toman": INITIAL_CAPITAL_TOMAN,
        "per_run_allocation_cap_toman": round(INITIAL_CAPITAL_TOMAN * ALLOCATION_FRACTION, 2),
        "portfolio_backtest": False,
        "shared_max_positions_enforced": False,
        "two_percent_risk_budget_enforced": False,
        "trailing_stop_simulated": False,
        "historical_order_book_available": False,
        "real_orders_submitted": 0,
        "scenarios": [],
    }

    for scenario in SCENARIOS:
        item = {
            "name": scenario["name"],
            "fee_rate_each_side": BASE_FEE_RATE,
            "markets": [],
            "errors": {},
        }
        for symbol, market in markets.items():
            try:
                item["markets"].append(_run_one(symbol, market, scenario))
            except Exception as exc:
                item["errors"][symbol] = {
                    "error_type": type(exc).__name__,
                    "message": str(exc)[:300],
                }
        item["summary"] = {
            "markets_attempted": len(markets),
            "markets_completed": len(item["markets"]),
            "markets_with_trades": sum(
                row["metrics"]["trade_count"] > 0 for row in item["markets"]
            ),
            "independent_trade_count": sum(
                row["metrics"]["trade_count"] for row in item["markets"]
            ),
            "mean_market_net_return_percent": (
                round(sum(row["metrics"]["net_return_percent"] for row in item["markets"])
                      / len(item["markets"]), 4)
                if item["markets"] else None
            ),
        }
        report["scenarios"].append(item)

    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(args.output),
        "report_type": report["report_type"],
        "portfolio_backtest": False,
        "real_orders_submitted": 0,
        "scenarios": [
            {
                "name": item["name"],
                "summary": item["summary"],
                "errors": item["errors"],
            }
            for item in report["scenarios"]
        ],
    }, ensure_ascii=False, indent=2))
    if not any(item["markets"] for item in report["scenarios"]):
        raise SystemExit("No market replay completed successfully.")


if __name__ == "__main__":
    main()
