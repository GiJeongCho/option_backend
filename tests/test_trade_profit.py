from __future__ import annotations

import unittest

from backend.app.trade_profit import attach_execution_profits
from backend.app.strategy_analysis_service import StrategyAnalysisService


class TradeProfitTest(unittest.TestCase):
    def pair(self, entry, exit_minute, price, exit_price):
        common = {"date": "20260112", "code": "PUT", "campaign": "1", "quantity": "1"}
        cost = round(price * 250000) + 500
        proceeds = round(exit_price * 250000) - 500
        return [
            {**common, "side": "BUY", "minute": str(entry), "price": str(price), "cash_flow": str(-cost)},
            {**common, "side": "SELL", "minute": str(exit_minute), "price": str(exit_price), "cash_flow": str(proceeds)},
        ]

    def test_later_entry_can_exit_first_without_fifo_misattribution(self):
        original = self.pair(912, 920, .6, 1.2) + self.pair(913, 915, .4, .8)
        enriched = attach_execution_profits(original, "S1-v0.2")
        ordered = sorted(enriched, key=lambda row: int(row["minute"]))
        first_exit = next(row for row in ordered if row["side"] == "SELL")
        self.assertEqual(first_exit["entryMinute"], 913)
        self.assertEqual(first_exit["realizedPnl"], 99000)
        self.assertEqual(first_exit["entryCashCost"], 100500)
        self.assertNotIn("executionId", original[0])
        self.assertIsNone(enriched[0]["realizedPnl"])

    def test_both_entry_and_exit_fees_are_included(self):
        rows = attach_execution_profits(self.pair(912, 915, .4, .4), "S1-v0.2")
        self.assertEqual(rows[1]["realizedPnl"], -1000)
        self.assertAlmostEqual(rows[1]["realizedReturnPct"], -1000 / 100500 * 100)
        self.assertEqual(rows[0]["executionId"], rows[1]["executionId"])

    def test_missing_or_different_quantity_pair_is_rejected(self):
        rows = self.pair(912, 915, .4, .8)
        with self.assertRaises(ValueError): attach_execution_profits(rows[:1], "S1-v0.2")
        rows[1]["quantity"] = "2"
        with self.assertRaises(ValueError): attach_execution_profits(rows, "S1-v0.2")

    def test_saved_main_profits_reconcile_without_repeating_campaign_pnl(self):
        service = StrategyAnalysisService()
        for family in ("S1",):
            for multiple in (2,):
                version = f"{family}-v0.{multiple}"
                with self.subTest(version=version):
                    data = service.strategy_trade_records(version, False)
                    realized = 0
                    for record in data["records"]:
                        buys = {trade["executionId"]: trade for trade in record["trades"] if trade["side"] == "BUY"}
                        exits = [trade for trade in record["trades"] if trade["side"] == "SELL"]
                        self.assertEqual(sum(trade["realizedPnl"] for trade in exits), record["pnl"])
                        for trade in exits:
                            self.assertEqual(trade["entryMinute"], buys[trade["executionId"]]["minute"])
                            self.assertEqual(trade["realizedPnl"], trade["cashFlow"] + buys[trade["executionId"]]["cashFlow"])
                        realized += sum(trade["realizedPnl"] for trade in exits)
                    self.assertEqual(realized, data["summary"]["totalPnl"])


if __name__ == "__main__":
    unittest.main()
