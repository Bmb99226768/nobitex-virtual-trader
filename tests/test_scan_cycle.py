import threading
import time
import unittest
from decimal import Decimal
from types import SimpleNamespace

from runtime.scan_cycle import run_scan_cycle


class FakeClient:
    def __init__(self):
        self.markets = [
            SimpleNamespace(symbol=f"{s}IRT", price_toman=Decimal("12000"),
                            day_change_percent=Decimal("1.2"))
            for s in ("AAA", "BBB", "CCC")
        ]
        self.calls = []

    def get_toman_markets(self):
        self.calls.append(("stats",))
        return tuple(self.markets)

    def get_candles(self, symbol, resolution, count):
        self.calls.append(("candles", symbol, resolution, count))
        return [resolution]

    def get_order_book(self, symbol):
        self.calls.append(("book", symbol))
        return SimpleNamespace(
            spread_percent=Decimal("0.5"), bids=(), asks=(),
            last_trade_price_toman=Decimal("12100"),
        )


def fake_analysis(**kwargs):
    return {
        "status": "ok",
        "timeframes": {"5m": {"close": 12000}},
        "setup": {"stage": "watch"},
        "explosive_opportunity": {"stage": "watch"},
    }


def fake_wave(symbol, analysis, previous_state=None, *, now):
    state = dict(previous_state or {})
    state["seen_at"] = now
    return {"state": state, "alert": None}


class ScanCycleTests(unittest.TestCase):
    def test_scans_rotating_batch_and_prioritizes_open_positions(self):
        client = FakeClient()
        result = run_scan_cycle(
            client, last_scanned_symbol="AAAIRT",
            open_positions=("CCCIRT",), batch_size=2,
            now=123, request_delay_seconds=0,
            analysis_fn=fake_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual([x["symbol"] for x in result["results"]],
                         ["CCCIRT", "BBBIRT"])
        self.assertEqual(result["last_scanned_symbol"], "BBBIRT")
        self.assertEqual(result["scanned_market_count"], 2)
        self.assertEqual(result["results"][0]["price_toman"], "12100")
        self.assertEqual(result["results"][0]["price_source"], "order_book_last_trade")
        self.assertEqual(result["request_count"], 11)
        self.assertEqual(result["request_metrics"]["get_toman_markets"]["count"], 1)
        self.assertEqual(result["request_metrics"]["get_candles"]["count"], 8)
        self.assertEqual(result["request_metrics"]["get_order_book"]["count"], 2)
        self.assertEqual(len(result["slowest_symbols"]), 2)
        self.assertTrue(all(item["elapsed_ms"] >= 0 for item in result["slowest_symbols"]))
        self.assertFalse(result["order_authorized"])
        self.assertEqual(result["paper_orders_executed"], 0)

    def test_bounded_concurrent_fetch_preserves_market_result_order(self):
        class ConcurrentClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.active_requests = 0
                self.max_active_requests = 0
                self.request_lock = threading.Lock()

            def _tracked(self, callback):
                with self.request_lock:
                    self.active_requests += 1
                    self.max_active_requests = max(
                        self.max_active_requests, self.active_requests
                    )
                try:
                    time.sleep(0.02)
                    return callback()
                finally:
                    with self.request_lock:
                        self.active_requests -= 1

            def get_candles(self, symbol, resolution, count):
                return self._tracked(
                    lambda: super(ConcurrentClient, self).get_candles(
                        symbol, resolution, count
                    )
                )

            def get_order_book(self, symbol):
                return self._tracked(
                    lambda: super(ConcurrentClient, self).get_order_book(symbol)
                )

        client = ConcurrentClient()
        result = run_scan_cycle(
            client, batch_size=3, now=123, request_delay_seconds=0,
            max_concurrency=3, analysis_fn=fake_analysis,
            wave_classifier=fake_wave,
        )

        self.assertGreater(client.max_active_requests, 1)
        self.assertLessEqual(client.max_active_requests, 3)
        self.assertEqual(
            [item["symbol"] for item in result["results"]],
            ["AAAIRT", "BBBIRT", "CCCIRT"],
        )
        self.assertEqual(result["max_concurrency"], 3)
        self.assertEqual(result["scanned_market_count"], 3)

    def test_default_cycle_scans_entire_eligible_universe(self):
        client = FakeClient()
        result = run_scan_cycle(
            client, now=124, request_delay_seconds=0,
            analysis_fn=fake_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(result["eligible_market_count"], 3)
        self.assertEqual(result["selected_market_count"], 3)
        self.assertEqual(result["scanned_market_count"], 3)
        self.assertEqual(
            [item["symbol"] for item in result["results"]],
            ["AAAIRT", "BBBIRT", "CCCIRT"],
        )

    def test_runner_can_force_complete_universe_even_when_batch_limit_is_smaller(self):
        client = FakeClient()
        result = run_scan_cycle(
            client, batch_size=2, scan_all_markets=True,
            now=125, request_delay_seconds=0,
            analysis_fn=fake_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(result["eligible_market_count"], 3)
        self.assertEqual(result["selected_market_count"], 3)
        self.assertEqual(result["scanned_market_count"], 3)

    def test_persists_wave_state_and_keeps_going_after_market_failure(self):
        client = FakeClient()
        original = client.get_candles

        def flaky(symbol, resolution, count):
            if symbol == "AAAIRT":
                raise RuntimeError("temporary API failure")
            return original(symbol, resolution, count)

        client.get_candles = flaky
        result = run_scan_cycle(
            client, batch_size=3, now=456, request_delay_seconds=0,
            analysis_fn=fake_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(result["failed_market_count"], 1)
        self.assertEqual(len(result["slowest_symbols"]), 3)
        self.assertEqual(
            next(item for item in result["slowest_symbols"] if item["symbol"] == "AAAIRT")["status"],
            "failed",
        )
        self.assertEqual(result["scanned_market_count"], 2)
        self.assertEqual(result["wave_states"]["BBBIRT"]["seen_at"], 456)
        self.assertEqual(result["wave_states"]["CCCIRT"]["seen_at"], 456)
        self.assertIsNone(result["last_scanned_symbol"])

    def test_analysis_failure_isolated_and_scan_continues(self):
        client = FakeClient()

        def flaky_analysis(**kwargs):
            if kwargs["symbol"] == "AAAIRT":
                raise RuntimeError("analysis failed")
            return fake_analysis(**kwargs)

        result = run_scan_cycle(
            client, batch_size=3, now=457, request_delay_seconds=0,
            max_concurrency=3, analysis_fn=flaky_analysis,
            wave_classifier=fake_wave,
        )

        self.assertEqual(result["failed_market_count"], 1)
        self.assertEqual(result["scanned_market_count"], 2)
        self.assertEqual(
            [item["symbol"] for item in result["results"]],
            ["BBBIRT", "CCCIRT"],
        )
        self.assertEqual(result["failures"][0]["symbol"], "AAAIRT")

    def test_middle_failure_does_not_skip_market_on_next_rotation(self):
        client = FakeClient()
        original = client.get_candles

        def flaky(symbol, resolution, count):
            if symbol == "BBBIRT":
                raise RuntimeError("temporary API failure")
            return original(symbol, resolution, count)

        client.get_candles = flaky
        result = run_scan_cycle(
            client, batch_size=3, now=790, request_delay_seconds=0,
            analysis_fn=fake_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(result["scanned_market_count"], 2)
        self.assertEqual(result["last_scanned_symbol"], "AAAIRT")

    def test_failed_last_market_does_not_advance_cursor_past_it(self):
        client = FakeClient()
        original = client.get_candles

        def flaky(symbol, resolution, count):
            if symbol == "CCCIRT":
                raise RuntimeError("temporary API failure")
            return original(symbol, resolution, count)

        client.get_candles = flaky
        result = run_scan_cycle(
            client, batch_size=3, now=789, request_delay_seconds=0,
            analysis_fn=fake_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(result["scanned_market_count"], 2)
        self.assertEqual(result["last_scanned_symbol"], "BBBIRT")

    def test_candidate_watch_alert_is_emitted_once_per_cooldown_without_buy_approval(self):
        client = FakeClient()

        def candidate_analysis(**kwargs):
            return {
                "status": "ok",
                "timeframes": {"5m": {"close": 12000}},
                "setup": {"stage": "momentum_alert"},
                "explosive_opportunity": {"stage": "explosive_entry_candidate"},
                "short_wave": {"fast_momentum": {
                    "windows": {"5m": 0.8, "10m": 1.2, "15m": 1.5},
                }},
            }

        first = run_scan_cycle(
            client, now=10000, request_delay_seconds=0,
            analysis_fn=candidate_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(len(first["alerts"]), 3)
        self.assertEqual(first["alerts"][0]["type"], "entry_candidate_watch")
        self.assertIn("تأیید خرید نیست", first["alerts"][0]["message"])
        state = first["wave_states"]["AAAIRT"]
        second = run_scan_cycle(
            client, wave_states=first["wave_states"], now=11000,
            request_delay_seconds=0, analysis_fn=candidate_analysis,
            wave_classifier=fake_wave,
        )
        self.assertEqual(second["alerts"], [])

    def test_independent_swing_candidate_emits_watch_alert(self):
        client = FakeClient()

        def swing_analysis(**kwargs):
            return {
                "status": "ok",
                "timeframes": {"5m": {"close": 12000}},
                "setup": {"stage": "watch"},
                "explosive_opportunity": {"stage": "watch"},
                "swing_opportunity": {
                    "stage": "swing_entry_candidate",
                    "score": 82,
                    "metrics": {"return_72h_percent": 6.2},
                },
            }

        result = run_scan_cycle(
            client, now=11500, request_delay_seconds=0,
            analysis_fn=swing_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(len(result["alerts"]), 3)
        self.assertTrue(all(x["type"] == "entry_candidate_watch" for x in result["alerts"]))
        self.assertIn("موتور چندروزه: swing_entry_candidate", result["alerts"][0]["message"])

    def test_not_ready_explosive_candidate_does_not_emit_candidate_watch_alert(self):
        client = FakeClient()

        def not_ready_analysis(**kwargs):
            return {
                "status": "ok",
                "timeframes": {"5m": {"close": 12000}},
                "setup": {"stage": "not_ready"},
                "explosive_opportunity": {"stage": "explosive_entry_candidate"},
                "short_wave": {"fast_momentum": {
                    "windows": {"5m": 0.14, "10m": 0.14, "15m": 0.05},
                }},
            }

        result = run_scan_cycle(
            client, now=12000, request_delay_seconds=0,
            analysis_fn=not_ready_analysis, wave_classifier=fake_wave,
        )
        self.assertEqual(result["alerts"], [])

    def test_rejects_invalid_batch_and_delay(self):
        client = FakeClient()
        with self.assertRaises(ValueError):
            run_scan_cycle(client, batch_size=0)
        with self.assertRaises(ValueError):
            run_scan_cycle(client, request_delay_seconds=-1)
        with self.assertRaises(ValueError):
            run_scan_cycle(client, max_concurrency=0)


if __name__ == "__main__":
    unittest.main()
