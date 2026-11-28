"""S11 specification boundaries and independently reconciled saved output."""
import csv
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'analysis/option_5x'))
import strategy11_halfcut_main_backtest as s11
from backend.app.strategy_analysis_service import StrategyAnalysisService

e = s11.engine
OUT = Path(e.OUT)


def bar(o, c=None, h=None, l=None, v=100, row=2):
    c = o if c is None else c
    h, l = max(o, c) if h is None else h, min(o, c) if l is None else l
    return dict(o=o/100, c=c/100, h=h/100, l=l/100, oc=o, cc=c, hc=h, lc=l, v=v, row=row)


def plan(code="A", p0=60, activation=911, own_half=None):
    return dict(code=code, opp="P", p0=p0, opp_p0=60, signal=911, activation=activation, own_half=own_half)


class MainRules(unittest.TestCase):
    def test_p0_field_order_and_first_eligible_bar(self):
        self.assertEqual(e.p0_of({900: bar(30, 39, 42, 29), 901: bar(60)}), (42, 900, "h"))
        self.assertIsNone(e.p0_of({859: bar(50), 911: bar(50)}))

    def test_principal_only_quantity_can_leave_negative_fee_balance(self):
        with patch.object(e, "BUDGET", 100000):
            lot, = e.buy_lots({"bars": {"A": {912: bar(39, h=42)}}}, [plan()])
        self.assertEqual((lot["qty"], lot["budget_before"], lot["budget_after"]), (1, 100000, -500))

    def test_candidate_order_does_not_follow_input_order(self):
        day = {"bars": {"B": {912: bar(39, h=42)}, "A": {912: bar(39, h=42)}}}
        lots = e.buy_lots(day, [plan("B", 70), plan("A", 60)])
        self.assertEqual([x["code"] for x in lots], ["A", "B"])

    def test_no_activation_bar_order_and_own_half_cutoff(self):
        bars = {911: bar(39, h=42), 912: bar(39, h=42), 913: bar(39, h=42)}
        lots = e.buy_lots({"bars": {"A": bars}}, [plan(own_half=912)])
        self.assertEqual([x["buy_minute"] for x in lots], [912])

    def test_entry_high_guard_half_guard_tick_threshold_volume(self):
        for bars in ({912: bar(39)}, {912: bar(29, h=40)}, {912: bar(39, h=42, v=9)}):
            self.assertEqual(e.buy_lots({"bars": {"A": bars}}, [plan()]), [])
        lots = e.buy_lots({"bars": {"A": {912: bar(1000, h=1005)}}}, [plan()])
        self.assertEqual(lots[0]["buy"], 1005)

    def test_target_touch_is_insufficient_and_gap_up_is_better_fill(self):
        lot = dict(buy=40, buy_minute=912, stop=None)
        self.assertEqual(e.exit_lot({913: bar(75, 70, 80, 65)}, lot, 2)[2], "last_close")
        self.assertEqual(e.exit_lot({913: bar(95, 90, 100, 85)}, lot, 2)[:3], (913, 95, "target"))

    def test_stop_precedes_target_and_uses_gap_down_open(self):
        lot = dict(buy=60, buy_minute=912, stop=5)
        self.assertEqual(e.exit_lot({913: bar(3, 130, 140, 2)}, lot, 2)[:3], (913, 3, "stop"))

    def test_target_rounding_and_tick_change_at_ten(self):
        lot = dict(buy=334, buy_minute=912, stop=None)
        # 3 x 3.34 = 10.02 -> target 10.05; high must reach 10.10.
        self.assertEqual(e.exit_lot({913: bar(900, 900, 1009, 800)}, lot, 3)[2], "last_close")
        self.assertEqual(e.exit_lot({913: bar(900, 900, 1010, 800)}, lot, 3)[:3], (913, 1005, "target"))

    def test_no_same_bar_exit_and_last_actual_close(self):
        lot = dict(buy=40, buy_minute=912, stop=5)
        self.assertEqual(e.exit_lot({912: bar(40, 90, 100, 1), 914: bar(50)}, lot, 2)[:3], (914, 50, "last_close"))

    def test_signal_must_have_own_actual_bar_and_be_before_eleven(self):
        for own, signal in ({900: bar(60)}, 911), ({900: bar(60), 1100: bar(45)}, 1100):
            day = dict(bars={"A": own, "P": {900: bar(60), signal: bar(20)}},
                       side={"A": "CALL", "P": "PUT"}, invalid={}, conflict=False)
            status, plans, _ = s11.plan_day(day, None)
            self.assertEqual((status, plans), ("ok", []))

    def test_missing_one_ma_prior_excludes_the_whole_day(self):
        day = dict(bars={"A": {900: bar(60), 911: bar(45)},
                         "B": {900: bar(60), 911: bar(80)},
                         "P": {900: bar(60), 911: bar(20)}},
                   side={"A": "CALL", "B": "CALL", "P": "PUT"}, invalid={}, conflict=False)
        status, plans, trace = s11.plan_day(day, None)
        self.assertEqual((status, plans), ("missing_prior_for_ma", []))
        self.assertEqual({x.get("entry_type") for x in trace if x.get("entry_type")}, {"below_p0", "ma120"})


class SavedReproduction(unittest.TestCase):
    def test_reference_lots_order_finances_and_excluded_days(self):
        summary = json.loads((OUT / "strategy11_summary.json").read_text(encoding="utf-8"))
        excluded = {x["expiry_date"] for x in summary["excluded_days"]}
        self.assertEqual((summary["candidate_expiry_days"], summary["computed_days"], len(excluded)), (297, 283, 14))
        for m, expected in ((2, 51948500), (3, 59303500), (4, 126871000), (5, 159088500)):
            with self.subTest(m=m):
                with (OUT / f"strategy11_v0{m}_x{m}_lots.csv").open(encoding="utf-8-sig") as f:
                    lots = list(csv.DictReader(f))
                year = [x for x in lots if x["date"].startswith("2026")]
                self.assertEqual((len(year), sum(int(x["pnl"]) for x in year)), (530, expected))
                with (OUT / f"strategy11_v0{m}_x{m}_daily.csv").open(encoding="utf-8-sig") as f:
                    daily = list(csv.DictReader(f))
                self.assertFalse(excluded & {x["date"] for x in daily})
                self.assertEqual(sum(int(x["pnl"]) for x in daily), sum(int(x["pnl"]) for x in lots))
                first = next(x for x in lots if x["date"] == "20260112" and x["code"] == "CAFAV6655")
                self.assertEqual(tuple(first[k] for k in ("opp", "signal", "activation", "buy_minute", "buy", "qty")),
                                 ("BAFAV6904", "911", "938", "939", "46", "2"))
                ordered = [x for x in lots if x["date"] == "20260202" and x["buy_minute"] == "912"]
                self.assertEqual([(x["code"], int(x["buy"]), int(x["qty"])) for x in ordered],
                                 [("BAFAY7750", 34, 18), ("BAFAY7727", 50, 22), ("BAFAY7701", 76, 3)])

    def test_api_exclusions_original_codes_and_profits(self):
        service = StrategyAnalysisService()
        detail = service.strategy_version_detail("S1-v0.2", "2026")
        self.assertEqual(detail["dataAvailability"]["excludedDays"], 12)
        self.assertEqual(detail["dataAvailability"]["computedDays"], 63)
        self.assertEqual(detail["dataAvailability"]["candidateDays"], 75)
        self.assertEqual(detail["summary"]["totalPnl"], 51948500)
        records = service.strategy_trade_records("S1-v0.2", False)["records"]
        sells = [t for r in records for t in r["trades"] if t["side"] == "SELL"]
        self.assertEqual(len(sells), 752)
        self.assertEqual(sum(t["realizedPnl"] for t in sells), 26708000)
        jan = next(r for r in records if r["date"] == "20260112" and "CAFAV6655" in r["code"])
        self.assertEqual(jan["code"], "KR4CAFAV6655")
        self.assertEqual(jan["pairSignal"]["ma120CrossMinute"], 938)
        self.assertTrue(jan["trades"][0]["executionContext"]["sourceBuyRow"] > 1)


if __name__ == "__main__":
    unittest.main()
