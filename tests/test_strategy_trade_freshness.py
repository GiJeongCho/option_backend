from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.strategy_analysis_service import StrategyAnalysisService


class StrategyTradeFreshnessTest(unittest.TestCase):
    def test_running_service_reads_replaced_trades_and_updates_revision(self):
        service = StrategyAnalysisService()
        label, daily, source = service._trade_sources()["S1-v0.2"]
        with tempfile.TemporaryDirectory() as directory:
            trades = Path(directory) / "trades.csv"
            trades.write_bytes(source.read_bytes())
            with patch.object(service, "_trade_sources", return_value={"S1-v0.2": (label, daily, trades)}):
                first = service.strategy_trade_records("S1-v0.2", False)
                again = service.strategy_trade_records("S1-v0.2", False)
                self.assertEqual(first["dataRevision"], again["dataRevision"])
                with trades.open(encoding="utf-8-sig") as stream:
                    rows = list(csv.DictReader(stream))
                original = rows[0]["price"]
                rows[0]["price"] = "0.1234"
                with trades.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
                latest = service.strategy_trade_records("S1-v0.2", False)
                self.assertNotEqual(first["dataRevision"], latest["dataRevision"])
                record = next(record for record in latest["records"]
                              if record["date"] == rows[0]["date"] and record["code"] == rows[0]["code"])
                self.assertTrue(any(trade["price"] == .1234 for trade in record["trades"]))
                self.assertNotEqual(original, rows[0]["price"])

    def test_trade_endpoint_disables_http_caching(self):
        from fastapi import Response
        from backend.app.main import strategy_trade_records

        response = Response()
        result = strategy_trade_records(response, "S1-v0.2", False)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(result["dataRevision"])


if __name__ == "__main__":
    unittest.main()
