"""S11 real UI, original-code candles and fresh in-process API; no server restart."""
import csv
import io
import json
import sys
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
from backend.app.main import app
from backend.app.strategy_analysis_service import StrategyAnalysisService
from backend.tests.check_s8_chart_browser import GET_CHARTS


def run():
    client, service = TestClient(app), StrategyAnalysisService()
    version = 'S11-v0.2'
    records = service.strategy_trade_records(version, False)
    selected = [r for r in records['records'] if (r['date'],r['code']) in
                {('20260112','KR4CAFAV6655'), ('20260129','KR4C09EN7527')}]
    assert len(selected) == 2
    directory = ROOT/'backend/analysis/option_5x/temp'
    directory.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        page = browser.new_page(viewport={'width':1600,'height':1100}, accept_downloads=True)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        failures = []
        def api(route):
            parsed = urlparse(route.request.url)
            query = parse_qs(parsed.query)
            response = client.get(parsed.path+('?' + parsed.query if parsed.query else ''))
            body = response.content
            if parsed.path.endswith('/trade-records') and query.get('strategy') == [version]:
                data = response.json()
                data['records'] = selected
                data['count'] = len(selected)
                body = json.dumps(data).encode()
            if response.status_code >= 400: failures.append({'url':route.request.url,'status':response.status_code,'body':response.text[:500]})
            route.fulfill(status=response.status_code, content_type='application/json', body=body,
                          headers={'Access-Control-Allow-Origin':'*','Cache-Control':'no-store'})
        page.route('**/api/**', api)
        page.goto('http://127.0.0.1:5173/#strategy-analysis', wait_until='networkidle')
        if not page.locator('.strategy-other-toggle input').count():
            print(json.dumps({'body':page.locator('body').inner_text()[:2200],'errors':errors,'failures':failures},ensure_ascii=True),flush=True)
        page.locator('.strategy-other-toggle input').check()
        page.locator('select').first.select_option(version)
        page.wait_for_load_state('networkidle')
        page.locator('#strategy-version-year').select_option('2026')
        page.wait_for_load_state('networkidle')
        availability = page.locator('details.strategy-result-interpretation')
        page.wait_for_function("document.querySelector('details.strategy-result-interpretation')?.textContent.includes('계산 63일')")
        assert '12' in availability.inner_text(), availability.inner_text()
        assert '259.74' in page.locator('.strategy-description-snapshot').inner_text()
        section = page.locator('#strategy-trade-inspector')
        section.locator('.strategy-trade-controls select').nth(2).select_option('all')
        page.wait_for_load_state('networkidle')
        for record in selected:
            section.locator('.strategy-trade-list button').filter(has_text=record['code']).first.click()
            page.wait_for_load_state('networkidle')
            page.wait_for_timeout(300)
            assert not section.locator('[role=alert]').count(), section.inner_text()[-1200:]
            charts = section.locator('.strategy-trade-chart')
            state = charts.evaluate(f'''node => ({{charts:({GET_CHARTS})(node).map(s=>({{
              markers:s.markers.markers(), candleCount:s.candles.data().length,
              ma120:s.mas.get(120).data().length
            }}))}})''')
            assert len(state['charts']) == 2 and all(x['candleCount'] > 0 for x in state['charts'])
            markers = state['charts'][0]['markers']
            for trade in record['trades']:
                stamp = next(x['time'] for x in client.get('/api/options/bars',params={'date':record['date'],'code':record['code'],'session':'day','minute_grid':True}).json()['bars'] if x['sortKey']==trade['minute'])
                assert any(x['time']==stamp and ('B1' if trade['side']=='BUY' else 'S2') in x['text'] for x in markers)
            charts.screenshot(path=str(directory/f"s11_{record['date']}.png"))
        with page.expect_download(timeout=60000) as download:
            section.locator('button.trade-csv-download').last.click()
        csvpath = directory/'s11_browser.csv'
        download.value.save_as(csvpath)
        rows = list(csv.reader(io.StringIO(csvpath.read_text(encoding='utf-8-sig'))))
        assert len(rows[0]) == 55 and len(rows)-1 == sum(len(r['trades']) for r in selected)
        assert sum(int(r[38]) for r in rows[1:] if r[38]) == sum(r['pnl'] for r in selected)
        assert all(r[43] and int(r[44]) > 1 and r[45] and int(r[46]) > 1 for r in rows[1:])
        # API-backed S11 document is registered independently of bundled legacy docs.
        doc = service.strategy_version_logic(version)
        assert 'S11' in json.dumps(doc, ensure_ascii=False)
        optional_missing = [x for x in failures if '/api/market-context?' in x['url'] and x['status']==404]
        unexpected = [x for x in failures if x not in optional_missing]
        assert not errors and not unexpected, (errors, unexpected)
        print(json.dumps({'records':len(selected),'csv_rows':len(rows)-1,'csv_columns':55,'page_errors':errors,'api_failures':unexpected,'optional_market_context_missing':len(optional_missing)}))
        browser.close()


if __name__ == '__main__': run()
