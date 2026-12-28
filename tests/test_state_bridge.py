import unittest

from runtime.state_bridge import StateBridgeError, validate_state_payload


class StateBridgeValidationTests(unittest.TestCase):
    def valid_payload(self):
        return {
            "expected_version": 0,
            "timestamp": 1_800_000_000,
            "broker_snapshot": {
                "version": 1, "initial_cash": "5000000", "cash": "5000000",
                "max_positions": 3, "sequence": 0, "positions": {},
                "orders": {}, "fills": [], "closed_trades": [],
            },
            "wave_states": {"BTCIRT": {"active": False}},
            "last_scanned_symbol": "BTCIRT",
        }

    def test_accepts_valid_virtual_state(self):
        payload = validate_state_payload(self.valid_payload())
        self.assertEqual(payload["expected_version"], 0)

    def test_rejects_non_irt_or_invalid_wave_state(self):
        payload = self.valid_payload()
        payload["wave_states"] = {"BTCUSDT": {}}
        with self.assertRaises(StateBridgeError):
            validate_state_payload(payload)

    def test_accepts_both_realtime_event_types_and_rejects_unknown_event_type(self):
        payload = self.valid_payload()
        payload["event_metadata"] = {"stream_event_id": "nobitex-realtime:7:BTCIRT:1800000000000"}
        for event_type in ("realtime_market_watch", "realtime_position_watch"):
            payload["event_type"] = event_type
            self.assertEqual(validate_state_payload(payload)["event_type"], event_type)
        payload["event_type"] = "unexpected"
        with self.assertRaises(StateBridgeError):
            validate_state_payload(payload)

    def test_rejects_bad_cursor_and_version(self):
        payload = self.valid_payload()
        payload["last_scanned_symbol"] = "BTCUSDT"
        with self.assertRaises(StateBridgeError):
            validate_state_payload(payload)
        payload = self.valid_payload()
        payload["expected_version"] = True
        with self.assertRaises(StateBridgeError):
            validate_state_payload(payload)


if __name__ == "__main__":
    unittest.main()
