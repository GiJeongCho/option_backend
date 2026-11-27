"""Compare every S8 chart annotation and CSV row using the real frontend helpers.

Run from repository root: python -B backend/analysis/option_5x/audit_s8_chart_export.py
The fixture contains only actual current/previous daytime bars, not night sessions.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from backend.app.data_service import MarketDataService
from backend.app.strategy_analysis_service import StrategyAnalysisService


def run():
    service = StrategyAnalysisService()
    market = MarketDataService()
    new_spec = "--s10" in sys.argv
    main_spec = "--s11" in sys.argv
    versions = ([f"S11-v0.{multiple}" for multiple in (2, 3, 4, 5)] if main_spec else
                [f"S10-v0.{multiple}" for multiple in (2, 3, 4, 5)] if new_spec
                else [f"S8-v0.{multiple}" for multiple in (2, 3, 4)])
    datasets = {version: service.strategy_trade_records(version, False) for version in versions}
    records = {}
    for version, dataset in datasets.items():
        for record in dataset["records"]:
            records.setdefault((record["date"], record["code"]), {})[version] = record

    directory = ROOT / "backend/analysis/option_5x/temp"
    directory.mkdir(exist_ok=True)
    family = "s11" if main_spec else "s10" if new_spec else "s8"
    fixture = directory / f"{family}_chart_export_fixture.jsonl"
    with fixture.open("w", encoding="utf-8") as stream:
        for index, ((date, code), variants) in enumerate(sorted(records.items()), 1):
            if main_spec:
                saved = variants[versions[0]]["pairSignal"]
                prior, prior_code = saved.get("ma120PriorDate"), saved.get("ma120PriorCode")
                series_bars = [{**bar, "tradingDate": prior} for bar in market.option_bar_grid(prior, prior_code)] if prior and prior_code else []
            else:
                series = market.option_series_bars(date, code)
                prior_dates = [value for value in series["tradingDates"] if value < date]
                prior = max(prior_dates) if prior_dates else ""
                series_bars = [bar for bar in series["bars"] if bar["tradingDate"] == prior]
            bars = market.option_bar_grid(date, code)
            opposite = variants[versions[0]]["pairSignal"]
            opposite_bars = market.option_bar_grid(date, opposite["code"])
            stream.write(json.dumps({"date": date, "code": code, "bars": bars,
                                     "seriesBars": series_bars, "oppositeBars": opposite_bars,
                                     "records": variants,
                                     "sources": {version: {key: datasets[version][key]
                                                           for key in ("dataRevision", "dataUpdatedAt")}
                                                 for version in versions}}) + "\n")
            if index % 50 == 0 or index == len(records):
                print(f"fixtures {index}/{len(records)}", flush=True)
    report = ROOT / "backend/analysis/option_5x/output" / f"{family}_chart_export_audit.json"
    subprocess.run(["node", str(ROOT / "frontend/scripts/audit-s8-chart-export.cjs"), str(fixture), str(report)],
                   cwd=ROOT, check=True)
    fixture.unlink()


if __name__ == "__main__":
    run()
