from __future__ import annotations

import unittest
from backend.tests import test_s8_p0_pairing as helpers

pair = helpers.pair


class S8PriceMA120CrossTest(unittest.TestCase):
    contract = staticmethod(helpers.S8P0PairingTest.contract)

    def test_price_cross_triggers_entry_before_ma5_cross(self):
        prior = self.contract("X", "CALL", [(900, .4, .4, .4, .4)])
        current = self.contract("X", "CALL", [
            (900, .4, .4, .4, .4), (911, .4, .4, .4, .4),
            (912, .3, .3, .3, .3), (913, .5, .5, .5, .5),
            (914, .6, .6, .6, .6), (915, .62, .65, .6, .63),
        ])
        slow = pair.ma120_for_day(current, prior)
        fast = pair.gap_ma_for_day(current, prior, 5)
        start = pair.IDX[911]
        self.assertEqual(pair.ma_cross_up(current, slow, start), pair.IDX[913])
        self.assertEqual(pair.ma5_cross_up(current, fast, slow, start), pair.IDX[914])
        positions = pair.buy_side([("X", current, .4, pair.IDX[900])], 5_000_000,
                                  start, {"X": slow})
        self.assertEqual(positions[0]["ma120_cross_minute"], 913)
        self.assertEqual(positions[0]["fill_minute"], 914)
        self.assertAlmostEqual(positions[0]["fill_price"], .61)
        self.assertGreater(positions[0]["ma120_cross_close"], positions[0]["ma120_cross_value"])
        self.assertEqual(positions[0]["ma120_cross_type"], "price_ma120")
        self.assertEqual(positions[0]["ma120_cross_ma5"], "")

    def test_already_above_before_signal_requires_a_new_cross(self):
        prior = self.contract("X", "CALL", [(900, .4, .4, .4, .4)])
        current = self.contract("X", "CALL", [(900, .4, .8, .4, .8), (911, .8, .8, .8, .8)])
        self.assertIsNone(pair.ma_cross_up(current, pair.ma120_for_day(current, prior), pair.IDX[911]))

    def test_equal_flat_price_does_not_cross_due_to_roundoff(self):
        prior = self.contract("X", "CALL", [(900, .4, .4, .4, .4)])
        current = self.contract("X", "CALL", [(900, .4, .4, .4, .4), (911, .4, .4, .4, .4)])
        self.assertIsNone(pair.ma_cross_up(current, pair.ma120_for_day(current, prior), pair.IDX[911]))

    def test_ma5_uses_the_same_gap_adjusted_prior_day_as_ma120(self):
        prior = self.contract("X", "CALL", [(900, .2, .2, .2, .2)])
        current = self.contract("X", "CALL", [(900, .4, .8, .4, .8)])
        fast = pair.gap_ma_for_day(current, prior, 5)
        self.assertAlmostEqual(fast[pair.IDX[900]], (4 * .4 + .8) / 5)
        self.assertIsNone(fast[pair.IDX[859]])


if __name__ == "__main__":
    unittest.main()
