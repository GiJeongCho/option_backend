"""Reproduce known audit findings without changing operational strategy rules.

These assertions demonstrate the current limitations; they are not a claim that
the strategy is live-executable. Update them alongside an eventual engine fix.
"""
from __future__ import annotations

import csv
import io
import unittest
from decimal import Decimal
from unittest.mock import Mock

from backend.tests import test_s8_p0_pairing as helpers

pair = helpers.pair


class S8AuditReproductionTest(unittest.TestCase):
    def test_ma_float_boundary_can_miss_a_mathematical_cross(self):
        factory = helpers.S8P0PairingTest.contract
        prior = factory("X", "CALL", [(900, .48, .48, .48, .48)])
        current = factory("X", "CALL", [(900, .48, .48, .48, .48),
                                           (911, .48, .48, .48, .48), (912, .53, .53, .53, .53)])
        ma = pair.ma120_for_day(current, prior)
        exact_previous = sum([Decimal("0.48")] * 120) / 120
        self.assertEqual(exact_previous, Decimal("0.48"))
        self.assertLess(ma[pair.IDX[911]], .48)
        self.assertGreater(.53, ma[pair.IDX[912]])
        self.assertIsNone(pair.cross_up_idx(current, ma, pair.IDX[911]))

    def test_afternoon_second_bar_can_change_morning_pair_selection(self):
        fields = ["시장ID", "종목명", "기준시각", "시가", "고가", "저가", "종가", "거래량", "종목코드", "콜풋구분"]
        group = {"expiry_date": "20260112", "product_kind": "MONDAY", "series": "2601W2"}

        def replay(include_afternoon):
            text = io.StringIO()
            writer = csv.DictWriter(text, fieldnames=fields)
            writer.writeheader()
            contracts = [
                ("CALL", "C", "CALL", [(900, .6), (911, .5), (912, .51)]),
                ("NEAR", "P", "PUT", [(900, .58), (911, .2), (912, .2)]),
                ("EXACT", "P", "PUT", [(900, .6)] + ([(1300, .6)] if include_afternoon else [])),
            ]
            for code, name_side, side, bars in contracts:
                for minute, value in bars:
                    writer.writerow({"시장ID": "DRV", "종목명": f"코스피위클리M {name_side} 2601W2 680.0",
                                     "종목코드": code, "콜풋구분": side, "기준시각": str(minute),
                                     "시가": value, "고가": value, "저가": value, "종가": value, "거래량": 100})
            source = Mock()
            source.open.side_effect = lambda *args, **kwargs: io.StringIO(text.getvalue())
            _, positions = pair.build_day(group, source, None)
            return positions

        morning_only = replay(False)
        with_afternoon = replay(True)
        self.assertEqual([(p["code"], p["signal_code"], p["fill_minute"]) for p in morning_only], [("CALL", "NEAR", 912)])
        self.assertEqual(with_afternoon, [])


if __name__ == "__main__":
    unittest.main()
