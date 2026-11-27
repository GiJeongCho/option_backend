from __future__ import annotations

import unittest

from backend.tests import test_s8_p0_pairing as helpers
import strategy10_entry_stop_backtest as spec

base = helpers.base


def contract(code, side, prices):
    return base.build_contract(code, {"name": code, "call_put": side}, {
        minute: base.RawBar(minute, opening, high, low, close, volume)
        for minute, opening, high, low, close, volume in prices
    })


class S10EntryStopTest(unittest.TestCase):
    def position(self, p0, fill, bars):
        grid = contract("X", "CALL", [(900, p0, p0, p0, p0, 100),
                                        (912, fill - .01, fill + .01, fill - .01, fill, 100), *bars])
        return {"contract": grid, "fill_idx": helpers.pair.IDX[912], "fill_price": fill,
                "qty": 1, "buy_cost": round(fill * base.MULTIPLIER) + 500,
                "stop_price": spec.stop_price(p0, fill)}

    def test_floor_is_991_percent_of_p0_not_991_percent_loss(self):
        self.assertEqual(spec.stop_price(1, 1), .09)
        self.assertEqual(spec.stop_price(1.2, 1.3), .11)
        self.assertEqual(spec.stop_price(.4, .4), .03)
        self.assertIsNone(spec.stop_price(1, .99))

    def test_below_p0_fill_has_no_half_price_stop(self):
        p = self.position(1, .8, [(913, .4, .5, .01, .3, 100), (914, .3, .4, .2, .35, 100)])
        result = spec.exit_position(p, 2)
        self.assertEqual(result["reason"], "LAST_TRADE_CLOSE")
        self.assertEqual(result["price"], .35)

    def test_stop_wins_when_same_candle_also_touches_target(self):
        p = self.position(1, 1.1, [(913, 1.1, 2.2, .08, 2, 100)])
        result = spec.exit_position(p, 2)
        self.assertEqual(result["reason"], "STOP_P0_0991")
        self.assertEqual(result["price"], .09)

    def test_target_touch_is_enough_and_entry_candle_is_not_scanned(self):
        grid = contract("X", "CALL", [(900, 1, 1, 1, 1, 100),
            (912, 1.09, 3, .01, 1.1, 100), (913, 1.1, 2.2, 1, 2, 100)])
        p = {"contract": grid, "fill_idx": helpers.pair.IDX[912], "fill_price": 1.1,
             "qty": 1, "buy_cost": 275500, "stop_price": .09}
        result = spec.exit_position(p, 2)
        self.assertEqual(result["reason"], "TARGET_2X_ALL")
        self.assertEqual(result["minute"], 913)
        self.assertEqual(result["price"], 2.2)

    def test_archived_outputs_tie_per_fill_profits_to_daily(self):
        from collections import defaultdict
        from decimal import Decimal, ROUND_FLOOR
        from backend.app.strategy_analysis_service import StrategyAnalysisService
        service = StrategyAnalysisService()
        for multiple in (2, 3, 4, 5):
            version = f"S10-v0.{multiple}"
            daily_path = service.output_dir / f"strategy10_v0{multiple}_x{multiple}_daily.csv"
            trade_path = service.output_dir / f"strategy10_v0{multiple}_x{multiple}_trades.csv"
            rows = service._read_csv(trade_path)
            profits, costs = defaultdict(int), defaultdict(int)
            for buy, sell in zip(rows[::2], rows[1::2]):
                self.assertEqual(buy["side"], "BUY")
                self.assertEqual(sell["side"], "SELL")
                self.assertEqual(buy["execution_id"], sell["execution_id"])
                self.assertGreater(int(sell["minute"]), int(buy["minute"]))
                self.assertGreater(int(buy["minute"]), int(buy["order_ready_minute"]) - 1)
                self.assertLessEqual(int(buy["minute"]), 1100)
                fill, p0 = Decimal(buy["price"]), Decimal(buy["own_p0"])
                self.assertGreater(fill, p0 / 2)
                if fill < p0:
                    self.assertEqual(buy["stop_policy"], "NO_PRICE_STOP")
                    self.assertEqual(buy["stop_price"], "")
                    self.assertNotEqual(sell["reason"], "STOP_P0_0991")
                else:
                    expected = (p0 * Decimal('.0991') / Decimal('.01')).to_integral_value(rounding=ROUND_FLOOR) * Decimal('.01')
                    self.assertEqual(Decimal(buy["stop_price"]), expected)
                profits[buy["date"]] += int(buy["cash_flow"]) + int(sell["cash_flow"])
                costs[buy["date"]] -= int(buy["cash_flow"])
            self.assertTrue(all(cost <= 5_000_000 for cost in costs.values()))
            for day in service._read_csv(daily_path):
                self.assertEqual(int(day["pnl"]), profits[day["date"]])
            # Retired strategies have no public API; raw historical files remain auditable.
            self.assertNotIn(version, service._trade_sources())

    def test_high_filter_delays_fill_and_budget_includes_fees(self):
        own = contract("CALL", "CALL", [(900, .6, .6, .6, .6, 100), (911, .5, .5, .5, .5, 100),
                                          (912, .5, .5, .49, .5, 100), (913, .5, .6, .49, .52, 10000)])
        opposite = contract("PUT", "PUT", [(900, .58, .58, .58, .58, 100), (911, .2, .2, .2, .2, 100),
                                             (912, .2, .2, .2, .2, 100)])
        group = {"series": "2601W2", "product_kind": "MONDAY", "expiry_date": "20260112"}
        positions = spec.build_positions(group, {"CALL": own, "PUT": opposite}, {})
        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0]["fill_minute"], 913)
        self.assertEqual(positions[0]["fill_price"], .51)
        self.assertEqual(positions[0]["qty"], 39)
        self.assertLessEqual(sum(p["buy_cost"] for p in positions), 5_000_000)
        self.assertEqual(positions[0]["stop_policy"], "NO_PRICE_STOP")

    def test_ma_branch_is_not_the_basis_for_stop_policy(self):
        p = self.position(.6, .55, [(913, .1, .15, .01, .1, 100)])
        p["branch"] = "ma120_cross"
        self.assertIsNone(p["stop_price"])
        self.assertEqual(spec.exit_position(p, 2)["reason"], "LAST_TRADE_CLOSE")


if __name__ == "__main__":
    unittest.main()
