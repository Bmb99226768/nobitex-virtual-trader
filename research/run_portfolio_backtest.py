"""Three execution-cost scenarios for the shared-capital portfolio replay."""
import argparse, json
from pathlib import Path
from research.portfolio_backtest import PortfolioConfig, replay_portfolio
from research.strategy_adapter import build_multitimeframe_signal_fn

SCENARIOS=(
    ("optimistic",0.30,15),
    ("normal",0.80,50),
    ("stress",1.50,105),
)

def factory_for(spread):
    def factory(symbol,bundle):
        frames=bundle.get("timeframes") or {}
        return build_multitimeframe_signal_fn(
            candles_1h=(frames.get("1h") or {}).get("candles",[]),
            candles_4h=(frames.get("4h") or {}).get("candles",[]),
            symbol=symbol,assumed_spread_percent=spread)
    return factory

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--output",type=Path,default=Path("portfolio-backtest.json"))
    args=parser.parse_args()
    source=json.loads(args.input.read_text(encoding="utf-8"))
    markets=source.get("markets") or {}
    reports=[]
    for name,spread,slippage in SCENARIOS:
        report=replay_portfolio(markets,signal_fn_factory=factory_for(spread),
            config=PortfolioConfig(slippage_bps=slippage))
        report["scenario"]=name
        report["assumed_spread_percent_for_entry_gate"]=spread
        reports.append(report)
    output={"metadata":source.get("metadata") or {},"report_type":"three_scenario_shared_capital_portfolio_backtest",
            "source_markets":len(markets),"portfolio_backtest":True,"scenarios":reports}
    args.output.write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"output":str(args.output),"source_markets":len(markets),
        "scenarios":[{"name":r["scenario"],"trades":r["trade_count"],
        "net_return_percent":round(r["net_return_percent"],4),
        "max_drawdown_percent":round(r["max_drawdown_percent"],4),
        "win_rate_percent":round(r["win_rate_percent"],2),
        "profit_factor":r["profit_factor"],
        "max_positions":r["max_simultaneous_positions"],
        "rejected_entries":r["rejected_entries"],
        "signal_diagnostics":r["signal_diagnostics"]} for r in reports],
        "real_orders_submitted":0},ensure_ascii=False,indent=2))

if __name__=="__main__": main()
