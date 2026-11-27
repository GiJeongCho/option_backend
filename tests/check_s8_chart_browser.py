"""Browser regression: stale open screen -> fresh CSV + visible MA120/fill markers.

Run with Vite on 5173 and the existing data API available. Uses an isolated
headless Edge session and intercepts only this session's trade-record requests.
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


GET_CHARTS = """node => {
  const states=[]; const seen=new Set();
  for (const element of [node,...node.querySelectorAll('*')]) {
    let fiber=element[Object.keys(element).find(key=>key.startsWith('__reactFiber$'))];
    while(fiber) {
      if (fiber.type?.name==='OptionChart' && !seen.has(fiber)) {
        seen.add(fiber); let hook=fiber.memoizedState;
        while(hook) { const state=hook.memoizedState?.current;
          if(state?.chart && state?.candles) states.push(state);
          hook=hook.next;
        }
      } fiber=fiber.return;
    }
  } return states;
}"""


def run():
    latest = StrategyAnalysisService().strategy_trade_records("S8-v0.2", False)
    latest["records"] = [record for record in latest["records"] if record["date"] == "20260112"]
    latest["count"] = len(latest["records"])
    stale = copy.deepcopy(latest)
    stale["dataRevision"] = "old-ma5-test"
    for record in stale["records"]:
        for trade in record["trades"]:
            if trade["side"] == "BUY":
                trade["reason"] = "PAIR_ENTRY_MA5_MA120_CROSS"
    current = {"fresh": False, "requests": 0}
    directory = ROOT / "backend/analysis/option_5x/temp"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1100})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_records(route):
            query = parse_qs(urlparse(route.request.url).query)
            if query.get("strategy") != ["S8-v0.2"]:
                route.continue_()
                return
            current["requests"] += 1
            body = copy.deepcopy(latest if current["fresh"] else stale)
            body["lossesOnly"] = query.get("losses_only") == ["true"]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body),
                          headers={"Cache-Control": "no-store"})

        page.route("**/api/strategy-analysis/trade-records?**", route_records)
        page.goto("http://127.0.0.1:5173/#strategy-analysis", wait_until="networkidle")
        page.locator("select").first.select_option("S8-v0.2")
        section = page.locator("#strategy-trade-inspector")
        page.wait_for_function("document.querySelector('.strategy-trade-data-version')?.textContent.includes('old-ma5-test')")
        section.locator(".strategy-trade-list button").filter(has_text="KR4CAFAV6655").click()
        page.wait_for_load_state("networkidle")
        current["fresh"] = True
        with page.expect_download(timeout=60000) as pending:
            section.locator("button.trade-csv-download").last.click()
        download = pending.value
        output = directory / "s8_browser_latest.csv"
        download.save_as(output)
        with output.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        assert len(rows[0]) == 40
        buys = [row for row in rows[1:] if row[1] == "KR4CAFAV6655" and row[25]]
        assert len(buys) == 1
        row = buys[0]
        assert row[6:9] == ["09:39", "0.46", "2"], row
        assert row[27] == "09:38"
        assert row[31].startswith("B1 120 09:39")
        assert row[33] == latest["dataRevision"]
        exits = [row for row in rows[1:] if row[1] == "KR4CAFAV6655" and row[26]]
        assert exits[0][38] == "-124500"
        assert row[34] == exits[0][34]
        assert latest["dataRevision"][:8] in download.suggested_filename
        page.wait_for_load_state("networkidle")
        assert not section.locator("[role=alert]").count()
        assert latest["dataRevision"] in section.locator(".strategy-trade-data-version").first.inner_text()
        chart = section.locator(".strategy-trade-chart")
        summary = chart.evaluate(f"""node => {{
          const states=({GET_CHARTS})(node);
          return states.map(state=>({{
            range:state.chart.timeScale().getVisibleRange(),
            markers:state.markers.markers().map(marker=>({{
              ...marker, x:state.chart.timeScale().timeToCoordinate(marker.time),
              width:state.chart.timeScale().width(),
            }})),
            crossMA:state.mas.get(120).data().find(point=>point.time===1768178280)?.value,
          }}));
        }}""")
        assert len(summary) == 2
        for result in summary:
            for marker in result["markers"]:
                assert marker["x"] is not None and 0 <= marker["x"] <= marker["width"], marker
        assert abs(summary[0]["crossMA"] - .42271994535519125) < 1e-9
        # A user-selected viewport survives gap and MA toggles without snapping back.
        before = chart.evaluate(f"""async node => {{
          const state=({GET_CHARTS})(node)[0];
          state.chart.timeScale().setVisibleRange({{from:1768177200,to:1768179300}});
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          return state.chart.timeScale().getVisibleRange();
        }}""")
        page.wait_for_timeout(350)
        section.locator("label.inspector-gap-toggle input").first.uncheck()
        section.locator(".multiple-ma-legend button").filter(has_text="MA 120").click()
        section.locator(".multiple-ma-legend button").filter(has_text="MA 120").click()
        page.wait_for_timeout(350)
        after = chart.evaluate(f"node => ({{range:({GET_CHARTS})(node)[0].chart.timeScale().getVisibleRange()}})")["range"]
        assert before == after, (before, after)
        section.locator("label.inspector-gap-toggle input").first.check()
        section.locator(".strategy-chart-branch button").first.click()
        page.wait_for_timeout(350)
        page.set_viewport_size({"width": 1600, "height": 1100})
        chart.screenshot(path=str(directory / "s8_jan12_chart.png"))
        page.set_viewport_size({"width": 430, "height": 932})
        page.wait_for_function("document.querySelector('.strategy-trade-chart').getBoundingClientRect().width <= innerWidth")
        section.locator(".strategy-chart-branch button").first.click()
        page.wait_for_timeout(350)
        chart.screenshot(path=str(directory / "s8_jan12_chart_mobile.png"))
        assert not errors, errors
        print(json.dumps({"stale_to_fresh_csv": True, "viewport_kept": True,
                          "csv_rows": len(rows) - 1, "requests": current["requests"],
                          "revision": latest["dataRevision"], "charts": summary, "errors": errors}))
        browser.close()


if __name__ == "__main__":
    run()
