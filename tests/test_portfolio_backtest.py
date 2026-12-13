import unittest
from research.portfolio_backtest import PortfolioConfig, replay_portfolio


def bundle(prices):
    rows=[]
    for i,p in enumerate(prices):
        rows.append({"time":(i+1)*300,"open":p,"high":p*1.01,"low":p*.99,
                     "close":p,"volume":100,"is_closed":True})
    return {"timeframes":{"5m":{"candles":rows}}}


def factory(symbol,bundle_data):
    def signal(_symbol,history,current):
        if len(history)==29:
            return {"action":"buy","opportunity_score":90,"risk_context":{
                "atr_5m":10,"recent_candles_5m":[{"low":95} for _ in range(20)]}}
        return {"action":"hold"}
    return signal


class PortfolioTests(unittest.TestCase):
    def test_shared_capital_and_max_three_positions(self):
        markets={s:bundle([10000]*40) for s in ("AAAIRT","BBBIRT","CCCIRT","DDDIRT")}
        cfg=PortfolioConfig()
        result=replay_portfolio(markets,signal_fn_factory=factory,config=cfg)
        self.assertLessEqual(result["max_simultaneous_positions"],3)
        self.assertEqual(result["markets_replayed"],4)
        self.assertGreaterEqual(result["rejected_entries"].get("position_cap",0),1, msg=str({k:result[k] for k in ("rejected_entries","events","decisions_evaluated","max_simultaneous_positions")}))
        self.assertEqual(result["assumptions"]["real_orders_submitted"],0)

    def test_next_open_execution_and_costs(self):
        result=replay_portfolio({"AAAIRT":bundle([10000]*40)},signal_fn_factory=factory)
        self.assertEqual(result["trade_count"],1, msg=str({k:result[k] for k in ("rejected_entries","events","decisions_evaluated","markets_replayed")}))
        trade=result["trades"][0]
        self.assertEqual(trade["entry_time"],30*300)
        self.assertGreater(trade["entry_price_toman"],10000)
        self.assertGreater(trade["entry_fee_toman"],0)
        self.assertGreater(trade["exit_fee_toman"],0)

    def test_signal_diagnostics_explain_watch_decisions_without_trades(self):
        def watch_factory(symbol, bundle_data):
            def signal(_symbol, history, current):
                return {
                    "action": "hold",
                    "setup_stage": "not_ready",
                    "opportunity_stage": "watch",
                    "analysis_status": "insufficient_data",
                    "timeframe_statuses": {
                        "5m": "ok",
                        "15m": "insufficient_data",
                        "1h": "ok",
                        "4h": "ok",
                    },
                    "opportunity_blocks": [],
                    "opportunity_reasons": ["تحلیل چندتایم‌فریمی کامل نیست"],
                    "setup_reasons": ["داده ۱۵ دقیقه‌ای کافی نیست"],
                }
            return signal

        result = replay_portfolio(
            {"AAAIRT": bundle([10000] * 40)},
            signal_fn_factory=watch_factory,
        )
        diagnostics = result["signal_diagnostics"]
        self.assertEqual(result["trade_count"], 0)
        self.assertEqual(diagnostics["evaluated_signals"], 13)
        self.assertEqual(diagnostics["buy_signals"], 0)
        self.assertEqual(diagnostics["actions"], {"hold": 13})
        self.assertEqual(diagnostics["opportunity_stages"], {"watch": 13})
        self.assertEqual(
            diagnostics["timeframe_statuses"]["15m"],
            {"insufficient_data": 13},
        )
        self.assertEqual(
            diagnostics["opportunity_reasons"],
            {"تحلیل چندتایم‌فریمی کامل نیست": 13},
        )

    def test_invalid_risk_limits_rejected(self):
        with self.assertRaises(ValueError): PortfolioConfig(max_positions=4)
        with self.assertRaises(ValueError): PortfolioConfig(risk_percent_per_trade=2.1)
        with self.assertRaises(ValueError): PortfolioConfig(scan_interval_seconds=450)


if __name__=="__main__": unittest.main()
