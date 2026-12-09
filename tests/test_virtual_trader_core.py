import unittest

from virtual_trader.risk import calculate_position_size
from virtual_trader.trailing_stop import (
    StopState,
    advance_trailing_stop,
    initial_stop,
)


class RiskSizingTests(unittest.TestCase):
    def test_costs_are_included_and_loss_is_within_budget(self):
        result = calculate_position_size(
            entry_price=100,
            stop_price=95,
            risk_budget=60,
            max_position_value=2000,
            buy_fee_rate=0.001,
            sell_fee_rate=0.001,
            entry_slippage_rate=0.001,
            exit_slippage_rate=0.002,
        )
        self.assertLessEqual(result.estimated_total_loss, 60.000001)
        self.assertLessEqual(result.notional, 2000.000001)

    def test_allocation_can_cap_position(self):
        result = calculate_position_size(
            entry_price=100,
            stop_price=99,
            risk_budget=500,
            max_position_value=200,
            buy_fee_rate=0,
            sell_fee_rate=0,
            entry_slippage_rate=0,
            exit_slippage_rate=0,
        )
        self.assertTrue(result.capped_by_allocation)
        self.assertAlmostEqual(result.notional, 200)


class TrailingStopTests(unittest.TestCase):
    def _advance(self, state, *, price, atr=2, swing_low=None):
        return advance_trailing_stop(
            state,
            current_price=price,
            atr=atr,
            swing_low=swing_low,
            activation_atr=2,
            trail_atr_multiple=2,
            structure_buffer_atr=0.25,
        )

    def test_initial_stop_is_below_entry(self):
        stop = initial_stop(
            entry_price=100, support_price=97, atr=2,
            atr_multiple=2, support_buffer_atr=0.25,
        )
        self.assertLess(stop, 100)

    def test_stop_moves_up_but_never_down(self):
        state = StopState(entry_price=100, stop_price=95, high_watermark=100)
        raised = self._advance(state, price=110, swing_low=106)
        self.assertGreaterEqual(raised.stop_price, state.stop_price)
        self.assertFalse(raised.exit_triggered)

        pulled_back = self._advance(raised, price=107, swing_low=103)
        self.assertGreaterEqual(pulled_back.stop_price, raised.stop_price)
        self.assertEqual(pulled_back.high_watermark, 110)
        self.assertFalse(pulled_back.exit_triggered)

    def test_not_activated_keeps_initial_stop(self):
        state = StopState(entry_price=100, stop_price=95, high_watermark=100)
        updated = self._advance(state, price=101)
        self.assertFalse(updated.active)
        self.assertFalse(updated.exit_triggered)
        self.assertEqual(updated.stop_price, 95)

    def test_initial_stop_crossing_triggers_exit_before_trailing_activation(self):
        state = StopState(entry_price=100, stop_price=95, high_watermark=100)
        updated = self._advance(state, price=94)
        self.assertTrue(updated.exit_triggered)
        self.assertFalse(updated.active)
        self.assertEqual(updated.stop_price, 95)

    def test_crossed_new_trailing_stop_does_not_become_resting_stop(self):
        # High watermark proposes 106; current price is already below it.
        state = StopState(entry_price=100, stop_price=95, high_watermark=110, active=True)
        updated = self._advance(state, price=105, swing_low=None)
        self.assertTrue(updated.exit_triggered)
        self.assertEqual(updated.stop_price, 95)
        self.assertEqual(updated.high_watermark, 110)

    def test_trigger_is_latched_after_price_bounces(self):
        state = StopState(
            entry_price=100, stop_price=95, high_watermark=100,
            active=False, exit_triggered=True,
        )
        updated = self._advance(state, price=110)
        self.assertEqual(updated, state)

    def test_stop_equal_to_market_triggers_exit(self):
        state = StopState(entry_price=100, stop_price=95, high_watermark=100)
        updated = self._advance(state, price=95)
        self.assertTrue(updated.exit_triggered)
        self.assertEqual(updated.stop_price, 95)


if __name__ == "__main__":
    unittest.main()
