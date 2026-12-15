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
            "strategy": "ordinary",
            "position_value_toman": 120000,
            "risk_budget_toman": 100000,
            "estimated_loss_toman": 98000,
            "stop_diagnostics": {"actual_fill_stop_distance_percent": 2.5},
        }])
        self.assertEqual(len(messages), 1)
        message = messages[0]["message"]
        self.assertIn("\n", message)
        self.assertNotIn("\\n", message)
        self.assertIn("ارزش موقعیت: 120000 تومان", message)
        self.assertIn("بودجه ریسک این معامله: 100000 تومان", message)
        self.assertIn("فاصله از ورود: 2.5٪", message)
        self.assertIn("هدف سود ثابت ندارد", message)

    def test_paper_sell_notification_includes_realized_pnl(self):
        from runtime.github_actions_runner import _paper_trade_messages

        messages = _paper_trade_messages([{
            "symbol": "AAAIRT",
            "action": "exit_submitted",
            "stop_price": "11800",
            "realized_pnl_delta_toman": "12500",
            "exit_order": {
                "status": "filled",
                "filled_quantity": "10",
                "average_fill_price": "12250",
                "fees_toman": "306.25",
            },
        }])
        self.assertEqual(len(messages), 1)
        self.assertIn("سود/زیان تحقق‌یافته این خروج: 12500 تومان", messages[0]["message"])
        self.assertIn("میانگین قیمت اجرا: 12250 تومان", messages[0]["message"])

    def test_paper_trade_notifications_report_trailing_stop_advances(self):
        from runtime.github_actions_runner import _paper_trade_messages

        messages = _paper_trade_messages([{
            "symbol": "AAAIRT",
            "action": "holding",
            "stop_price": "11900",
            "stop_update": {
                "notify": True,
                "previous_stop_price": "11700",
                "new_stop_price": "11900",
                "improvement_percent": 1.7094,
                "trailing_active": True,
            },
        }])
        self.assertEqual(len(messages), 1)
        self.assertIn("حد قبلی: 11700 تومان", messages[0]["message"])
        self.assertIn("حد جدید: 11900 تومان", messages[0]["message"])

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
            return {
                "status": "ok",
                "timeframes": {"5m": five, "15m": other, "1h": other, "4h": other},
                "setup": {"stage": "buy_confirmed"},
                "short_wave": {"fast_momentum": {
                    "volume_demand_confirmed": True,
                    "volume_trend_ratio_3v3": 1.25,
                    "buy_pressure_proxy": 0.62,
                }},
                "explosive_opportunity": {"stage": "watch"},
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

    def test_failed_bale_alert_restores_previous_wave_state_for_retry(self):
        calls = []
        broker = PaperBroker()
        previous = {"active": False, "last_alert_time": 0}
        state = {"ok": True, "version": 2, "broker_snapshot": broker.snapshot(),
                 "wave_states": {"AAAIRT": previous}, "last_scanned_symbol": None}

        def request_json(url, *, method="GET", token, payload=None, timeout=20):
            calls.append((method, payload))
            if url.endswith("/internal/control"):
                return {"ok": True, "paused": False}
            if method == "GET":
                return state
            self.assertEqual(payload["wave_states"]["AAAIRT"], previous)
            return {"ok": True, "saved": True, "version": 3}

        def wave_classifier(symbol, analysis, previous_state=None, *, now):
            return {"state": {"active": True, "last_alert_time": now},
                    "alert": {"type": "wave_start", "message": "آغاز موج"}}

        result = run_once(
            bridge_url="https://worker.example", bridge_token="secret",
            batch_size=1, request_delay_seconds=0, now=123,
            market_client=FakeMarketClient(), request_json=request_json,
            bale_sender=lambda *args, **kwargs: {"sent": False},
            analysis_fn=fake_analysis, wave_classifier=wave_classifier,
        )
        self.assertEqual(result["alerts_failed"], 1)
        self.assertEqual(calls[-1][1]["wave_states"]["AAAIRT"], previous)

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


if __name__ == "__main__":
    unittest.main()
