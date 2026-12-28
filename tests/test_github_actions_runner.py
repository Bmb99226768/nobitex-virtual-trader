import unittest
from io import BytesIO
from urllib.error import HTTPError
from unittest.mock import patch

from runtime.github_actions_runner import (
    RunnerError, _request_json, _safe_http_error_diagnostics, build_state_payload, run_once,
)
from virtual_trader.paper_broker import PaperBroker


class FakeMarketClient:
    def get_toman_markets(self):
        from decimal import Decimal
        from types import SimpleNamespace
        return (SimpleNamespace(symbol="AAAIRT", price_toman=Decimal("12000"),
                                day_change_percent=Decimal("1")),)

    def get_candles(self, symbol, resolution, count):
        return [resolution]

    def get_order_book(self, symbol):
        from decimal import Decimal
        from types import SimpleNamespace
        return SimpleNamespace(spread_percent=Decimal("0.5"), bids=(), asks=())


def fake_analysis(**kwargs):
    return {"status": "ok", "timeframes": {"5m": {"close": 12000}},
            "setup": {"stage": "watch"}, "explosive_opportunity": {}}


def fake_wave(symbol, analysis, previous_state=None, *, now):
    return {"state": {"active": False, "seen": now}, "alert": None}


class RunnerTests(unittest.TestCase):
    def test_paper_trade_notifications_use_real_line_breaks(self):
        from runtime.github_actions_runner import _paper_trade_messages

        messages = _paper_trade_messages([{
            "symbol": "AAAIRT",
            "action": "buy_filled",
            "quantity": "10",
            "average_fill_price": "12000",
            "stop_price": "11700",
        }])
        self.assertEqual(len(messages), 1)
        message = messages[0]["message"]
        self.assertIn("\n", message)
        self.assertNotIn("\\n", message)
        self.assertIn("10.00", message)
        self.assertIn("12,000.00 تومان", message)
        self.assertIn("11,700.00 تومان", message)

    def test_sell_notification_displays_net_realized_pnl_and_percent(self):
        from runtime.github_actions_runner import _paper_trade_messages

        messages = _paper_trade_messages([{
            "symbol": "MMTIRT",
            "action": "exit_submitted",
            "stop_price": "47796.5",
            "realized_pnl_toman": "12500.75",
            "realized_pnl_percent": "4.25",
            "exit_order": {
                "status": "filled",
                "filled_quantity": "19.92",
                "average_fill_price": "48921",
                "fees_toman": "2436.07",
            },
        }])
        self.assertEqual(len(messages), 1)
        message = messages[0]["message"]
        self.assertIn("سود/زیان خالص این بخش: 12,500.75 تومان (4.25٪)", message)
        self.assertIn("کارمزد فروش: 2,436.07 تومان", message)
        self.assertIn("حد ضرر ثبت‌شده: 47,796.50 تومان", message)
        self.assertIn("هیچ سفارش واقعی", message)

    def test_sell_notification_marks_profit_unknown_when_pnl_missing(self):
        from runtime.github_actions_runner import _paper_trade_messages

        messages = _paper_trade_messages([{
            "symbol": "AAAIRT",
            "action": "exit_submitted",
            "exit_order": {
                "status": "filled",
                "filled_quantity": "1",
                "average_fill_price": "100",
                "fees_toman": "0.25",
            },
        }])
        self.assertIn("سود/زیان خالص این بخش: نامشخص", messages[0]["message"])

    def test_bale_notifications_include_instance_label(self):
        from runtime.github_actions_runner import _format_instance_message

        with patch.dict("os.environ", {"TRADER_INSTANCE_LABEL": "آزمایشی"}):
            self.assertEqual(
                _format_instance_message("آغاز چرخه"),
                "【ربات آزمایشی】\nآغاز چرخه",
            )
        with patch.dict("os.environ", {"TRADER_INSTANCE_LABEL": "اصلی"}):
            self.assertEqual(
                _format_instance_message("خرید مجازی"),
                "【ربات اصلی】\nخرید مجازی",
            )

    def test_builds_state_payload_without_mutating_virtual_portfolio(self):
        broker = PaperBroker()
        state = {"version": 4, "broker_snapshot": broker.snapshot()}
        scan = {"wave_states": {"AAAIRT": {"active": False}},
                "last_scanned_symbol": "AAAIRT"}
        payload = build_state_payload(state, scan, 100)
        self.assertEqual(payload["expected_version"], 4)
        self.assertEqual(payload["broker_snapshot"]["cash"], "5000000")
        self.assertEqual(payload["last_scanned_symbol"], "AAAIRT")

    def test_requires_https_bridge_and_token(self):
        with self.assertRaises(RunnerError):
            run_once(bridge_url="http://example.test", bridge_token="secret")

    def test_state_bridge_request_uses_explicit_user_agent(self):
        captured = {}

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"ok": true}'

        def fake_urlopen(request, timeout):
            captured["user_agent"] = request.get_header("User-agent")
            return Response()

        with patch("runtime.github_actions_runner.urlopen", side_effect=fake_urlopen):
            result = _request_json("https://worker.example/internal/state", token="secret")

        self.assertEqual(captured["user_agent"], "NobitexVirtualTrader/1.0")
        self.assertTrue(result["ok"])

    def test_http_error_diagnostics_include_cloudflare_ray_and_redact_token(self):
        error = HTTPError(
            "https://worker.example/internal/state",
            403,
            "Forbidden",
            {"CF-Ray": "abc123-test", "Server": "cloudflare",
             "Content-Type": "text/html"},
            BytesIO(b"<html>blocked secret-token</html>"),
        )
        detail = _safe_http_error_diagnostics(error, "secret-token")
        self.assertIn("cf-ray=abc123-test", detail)
        self.assertIn("server=cloudflare", detail)
        self.assertIn("[redacted]", detail)
        self.assertNotIn("secret-token", detail)

    def test_runner_persists_a_risk_sized_paper_entry(self):
        from decimal import Decimal
        from types import SimpleNamespace
        from virtual_trader.paper_execution import PaperExecutionConfig

        class CandidateClient:
            def get_toman_markets(self):
                return (SimpleNamespace(
                    symbol="AAAIRT", price_toman=Decimal("12000"),
                    day_change_percent=Decimal("1"),
                ),)

            def get_candles(self, symbol, resolution, count):
                return ()

            def get_order_book(self, symbol):
                level_bid = SimpleNamespace(price_toman=Decimal("11990"), quantity=Decimal("10000"))
                level_ask = SimpleNamespace(price_toman=Decimal("12010"), quantity=Decimal("10000"))
                return SimpleNamespace(
                    spread_percent=Decimal("0.1"),
                    bids=(level_bid,), asks=(level_ask,),
                )

        candles = [
            {"time": 1000 + i * 300, "open": 11900, "high": 12050,
             "low": 11800, "close": 12000, "volume": 100}
            for i in range(20)
        ]

        def candidate_analysis(**kwargs):
            up = {"status": "uptrend"}
            five = {
                "status": "ok", "close": 12000, "atr14": 100,
                "recent_candles": candles, "market_structure": up,
                "rsi14": 60, "macd_hist": 2, "rvol20": 1.5,
                "ema20": 12010, "ema50": 11950,
            }
            other = {"status": "ok", "market_structure": up}
            four_hour = {"status": "ok", "atr14": 240, "recent_candles": candles,
                         "market_structure": up}
            return {
                "status": "ok",
                "timeframes": {"5m": five, "15m": other, "1h": other, "4h": four_hour},
                "setup": {"stage": "buy_confirmed"},
                "short_wave": {"fast_momentum": {
                    "volume_demand_confirmed": True,
                    "volume_trend_ratio_3v3": 1.25,
                    "buy_pressure_proxy": 0.62,
                }},
                "explosive_opportunity": {"stage": "explosive_entry_candidate", "score": 5, "entry_authorized": True},
                "swing_opportunity": {"stage": "swing_entry_candidate", "score": 82, "entry_authorized": True},
            }

        state = {
            "ok": True, "version": 0,
            "broker_snapshot": PaperBroker().snapshot(),
            "wave_states": {}, "last_scanned_symbol": None,
        }
        saved_payloads = []

        def request_json(url, *, method="GET", token, payload=None, timeout=20):
            if url.endswith("/internal/control"):
                return {"ok": True, "paused": False}
            if method == "GET":
                return state
            saved_payloads.append(payload)
            self.assertIn("AAAIRT", payload["broker_snapshot"]["positions"])
            return {"ok": True, "saved": True, "version": 1}

        result = run_once(
            bridge_url="https://worker.example", bridge_token="secret",
            batch_size=1, request_delay_seconds=0, now=123,
            market_client=CandidateClient(), request_json=request_json,
            bale_sender=lambda *args, **kwargs: {"sent": True},
            analysis_fn=candidate_analysis,
            wave_classifier=lambda symbol, analysis, previous_state=None, *, now: {
                "state": {}, "alert": None,
            },
            paper_config=PaperExecutionConfig(fee_rate=0.001),
        )
        self.assertEqual(result["paper_orders_executed"], 1)
        self.assertEqual(result["paper_open_positions"], 1)
        self.assertEqual(result["risk_percent_per_trade"], 2.0)
        self.assertEqual(len(saved_payloads), 1)

    def test_wave_alerts_are_sent_to_bale_independently_of_paper_entries(self):
        calls = []
        broker = PaperBroker()
        state = {"ok": True, "version": 2, "broker_snapshot": broker.snapshot(),
                 "wave_states": {}, "last_scanned_symbol": None}
        saved_payloads = []

        def request_json(url, *, method="GET", token, payload=None, timeout=20):
            if url.endswith("/internal/control"):
                return {"ok": True, "paused": False}
            if method == "GET":
                return state
            saved_payloads.append(payload)
            return {"ok": True, "saved": True, "version": 3}

        def wave_classifier(symbol, analysis, previous_state=None, *, now):
            return {"state": {"active": True, "last_alert_time": now},
                    "alert": {"type": "wave_start", "message": "آغاز موج"}}

        result = run_once(
            bridge_url="https://worker.example", bridge_token="secret",
            batch_size=1, request_delay_seconds=0, now=123,
            market_client=FakeMarketClient(), request_json=request_json,
            bale_sender=lambda *args, **kwargs: calls.append(args[0]) or {"sent": True},
            analysis_fn=fake_analysis, wave_classifier=wave_classifier,
        )
        self.assertEqual(result["alerts_generated"], 1)
        self.assertEqual(result["alerts_sent"], 0)
        self.assertEqual(result["alerts_failed"], 0)
        self.assertEqual(calls, [])
        self.assertTrue(saved_payloads[0]["wave_states"]["AAAIRT"]["active"])

    def test_bale_notification_switch_suppresses_alerts_and_trade_messages(self):
        calls = []
        broker = PaperBroker()
        state = {"ok": True, "version": 2, "broker_snapshot": broker.snapshot(),
                 "wave_states": {}, "last_scanned_symbol": None}

        def request_json(url, *, method="GET", token, payload=None, timeout=20):
            if url.endswith("/internal/control"):
                return {"ok": True, "paused": False}
            if method == "GET":
                return state
            return {"ok": True, "saved": True, "version": 3}

        def wave_classifier(symbol, analysis, previous_state=None, *, now):
            return {"state": {"active": True},
                    "alert": {"type": "wave_start", "message": "آغاز موج"}}

        with patch.dict("os.environ", {"BALE_NOTIFICATIONS_ENABLED": "false"}):
            result = run_once(
                bridge_url="https://worker.example", bridge_token="secret",
                batch_size=1, request_delay_seconds=0, now=123,
                market_client=FakeMarketClient(), request_json=request_json,
                bale_sender=lambda *args, **kwargs: calls.append(args[0]) or {"sent": True},
                analysis_fn=fake_analysis, wave_classifier=wave_classifier,
            )

        self.assertFalse(result["bale_notifications_enabled"])
        self.assertEqual(result["alerts_generated"], 1)
        self.assertEqual(result["alerts_sent"], 0)
        self.assertEqual(result["paper_notifications_sent"], 0)
        self.assertEqual(calls, [])

    def test_open_position_valuation_reports_net_estimate_from_bid_depth(self):
        from decimal import Decimal
        from virtual_trader.paper_broker import PaperBroker
        from runtime.github_actions_runner import _open_position_valuation

        broker = PaperBroker(initial_cash=Decimal("5000"))
        book = {
            "asks": [{"price_toman": "11", "quantity": "1000"}],
            "bids": [{"price_toman": "10", "quantity": "1000"}],
        }
        broker.submit_market_buy(
            "AAAIRT", book, budget_toman="1000", fee_rate="0.0025", timestamp=1
        )
        result = _open_position_valuation(
            broker,
            {"results": [{"symbol": "AAAIRT", "order_book": book}]},
            fee_rate=0.0025, slippage_rate=0.001,
        )
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["depth_complete"])
        self.assertLess(Decimal(result[0]["estimated_unrealized_net_pnl_toman"]), 0)
        self.assertIn("estimated_unrealized_net_pnl_percent", result[0])

    def test_paused_runner_exits_before_state_read_scan_or_bale(self):
        calls = []

        class ForbiddenMarketClient:
            def get_toman_markets(self):
                raise AssertionError("market scan must not run while paused")

        def request_json(url, *, method="GET", token, payload=None, timeout=20):
            calls.append(url)
            return {"ok": True, "paused": True}

        def forbidden_bale(*args, **kwargs):
            raise AssertionError("Bale must not be called while paused")

        result = run_once(
            bridge_url="https://worker.example", bridge_token="secret",
            market_client=ForbiddenMarketClient(), request_json=request_json,
            bale_sender=forbidden_bale,
        )
        self.assertTrue(result["paused"])
        self.assertFalse(result["scan_started"])
        self.assertEqual(result["paper_orders_executed"], 0)
        self.assertEqual(calls, ["https://worker.example/internal/control"])

    def test_gets_state_scans_and_saves_before_returning(self):
        calls = []
        broker = PaperBroker()
        state = {"ok": True, "version": 0, "broker_snapshot": broker.snapshot(),
                 "wave_states": {}, "last_scanned_symbol": None}

        def request_json(url, *, method="GET", token, payload=None, timeout=20):
            calls.append((method, url, payload))
            if url.endswith("/internal/control"):
                return {"ok": True, "paused": False}
            if method == "GET":
                return state
            self.assertEqual(payload["expected_version"], 0)
            return {"ok": True, "saved": True, "version": 1}

        result = run_once(
            bridge_url="https://worker.example", bridge_token="secret",
            batch_size=1, request_delay_seconds=0, now=123,
            market_client=FakeMarketClient(), request_json=request_json,
            bale_sender=lambda *args, **kwargs: {"sent": True},
        )
        self.assertEqual([x[0] for x in calls], ["GET", "GET", "POST"])
        self.assertEqual(result["state_version"], 1)
        self.assertEqual(result["paper_orders_executed"], 0)
        self.assertFalse(result["trading_enabled"])
        self.assertEqual(result["entry_diagnostic_markets"], 1)
        self.assertEqual(result["entry_diagnostics"][0]["symbol"], "AAAIRT")
        self.assertIn("ordinary", result["entry_diagnostics"][0])
        self.assertIn("explosive", result["entry_diagnostics"][0])
        self.assertIn("swing", result["entry_diagnostics"][0])


if __name__ == "__main__":
    unittest.main()
