"""S10 UI smoke check, using fresh in-process API responses in headless Edge.

Does not restart the user's server. Market bars still come from their local API.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.app.strategy_analysis_service import StrategyAnalysisService
from backend.tests.check_s8_chart_browser import GET_CHARTS


def run():
    service = StrategyAnalysisService()
    version = "S10-v0.2"
    records = service.strategy_trade_records(version, False)
    selected = []
    for policy in ("NO_PRICE_STOP", "P0_0991_FLOOR"):
        selected.append(next(record for record in sorted(records["records"], key=lambda r: r["date"])
                             if record["date"].startswith("2026") and record["trades"][0]["stopPolicy"] == policy))
    directory = ROOT / "backend/analysis/option_5x/temp"
    directory.mkdir(exist_ok=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1100})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def fresh_api(route):
            parsed = urlparse(route.request.url)
            query = parse_qs(parsed.query)
            name = parsed.path.rsplit("/", 1)[-1]
            strategy = query.get("strategy", [version])[0]
            if name == "catalog": body = service.strategy_version_catalog()
            elif name == "comparison": body = service.strategy_version_comparison(query["strategies"][0].split(","))
            elif name == "version-detail": body = service.strategy_version_detail(strategy, query.get("year", [None])[0])
            elif name == "logic": body = service.strategy_version_logic(strategy)
            elif name == "performance-metrics": body = service.strategy_performance_metrics(strategy)
            elif name == "seed-backtest": body = service.strategy_seed_backtest(strategy, int(query["initialCash"][0]))
            elif name == "trade-records":
                body = service.strategy_trade_records(strategy, query.get("losses_only") == ["true"])
                if strategy == version:
                    body = copy.deepcopy(body)
                    body["records"] = selected
                    body["count"] = len(selected)
            else:
                route.continue_()
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        page.route("**/api/strategy-analysis/**", fresh_api)
        page.goto("http://127.0.0.1:5173/#strategy-analysis", wait_until="networkidle")
        page.locator("select").first.select_option(version)
        section = page.locator("#strategy-trade-inspector")
        page.wait_for_function("document.querySelector('#strategy-trade-inspector')?.textContent.includes('S10-v0.2')")
        section.locator(".strategy-trade-controls select").nth(2).select_option("all")
        page.wait_for_load_state("networkidle")
        with page.expect_download(timeout=60000) as pending:
            section.locator("button.trade-csv-download").last.click()
        output = directory / "s10_browser.csv"
        pending.value.save_as(output)
        rows = list(csv.reader(io.StringIO(output.read_text(encoding="utf-8-sig"))))
        assert len(rows[0]) == 40
        assert len(rows) - 1 == sum(len(record["trades"]) for record in selected)
        expected_pnl = sum(record["pnl"] for record in selected)
        assert sum(int(row[38]) for row in rows[1:] if row[38]) == expected_pnl
        for record in selected:
            section.locator(".strategy-trade-list button").filter(has_text=record["code"]).first.click()
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(200)
            policy = record["trades"][0]["stopPolicy"]
            chart = section.locator(".strategy-trade-chart")
            state = chart.evaluate(f"node => ({{lines:({GET_CHARTS})(node)[0].priceLines.map(line=>line.options())}})")
            assert any("\ub9e4\uc218\uc81c\uc678\uc120" in line["title"] for line in state["lines"])
            if policy == "P0_0991_FLOOR":
                stop = record["trades"][0]["stopPrice"]
                assert any(line["price"] == stop and "9.91%" in line["title"] for line in state["lines"])
            for row in rows[1:]:
                if row[1] != record["code"] or row[0].replace("-", "") != record["date"]: continue
                if policy == "NO_PRICE_STOP":
                    assert row[23] == ""
                    assert "\uac00\uaca9 \uc190\uc808 \uc5c6\uc74c" in row[13]
                else:
                    assert float(row[23]) == record["trades"][0]["stopPrice"]
            assert not chart.locator("[role=alert]").count()
            chart.screenshot(path=str(directory / f"s10_{policy}.png"))
        page.locator("button.seed-backtest-run").click()
        page.wait_for_function("document.querySelector('.seed-backtest-result')?.textContent.includes('174')")
        assert "-84.72%" in page.locator(".seed-backtest-result").inner_text()
        assert not errors, errors
        print(json.dumps({"version": version, "policies": [r["trades"][0]["stopPolicy"] for r in selected],
                          "csv_rows": len(rows) - 1, "csv_realized_pnl": expected_pnl,
                          "seed_return_pct": -84.7175, "errors": errors}))
        browser.close()


if __name__ == "__main__":
    run()
