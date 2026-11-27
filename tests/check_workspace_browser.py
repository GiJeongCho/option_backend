"""Verify desktop/mobile navigation, active strategy, drilldown and XLSX downloads."""
import io
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.app.main import app
from backend.tests.check_s8_chart_browser import GET_CHARTS


def run():
    client = TestClient(app)
    directory = ROOT/'backend/analysis/option_5x/temp'
    directory.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        page = browser.new_page(viewport={'width':1560,'height':1100}, accept_downloads=True)
        errors, failures = [], []
        page.on('pageerror',lambda error:errors.append(str(error)))
        def api(route):
            parsed = urlparse(route.request.url)
            response = client.get(parsed.path+('?' + parsed.query if parsed.query else ''))
            if response.status_code >= 400 and '/market-context' not in parsed.path:
                failures.append({'url':route.request.url,'status':response.status_code,'body':response.text[:300]})
            headers = {'Access-Control-Allow-Origin':'*','Cache-Control':'no-store'}
            if 'content-disposition' in response.headers: headers['Content-Disposition']=response.headers['content-disposition']
            route.fulfill(status=response.status_code,content_type=response.headers.get('content-type','application/json'),body=response.content,headers=headers)
        page.route('**/api/**', api)
        page.route_web_socket('**/api/paper/stream', lambda ws: ws.send(json.dumps(client.get('/api/paper/status').json())))
        page.goto('http://127.0.0.1:5173/',wait_until='networkidle')
        expect(page.get_by_role('heading',name='어떤 분석을 시작할까요?')).to_be_visible()
        assert not page.get_by_text('차트·백테스트',exact=True).count()
        page.get_by_role('navigation',name='주 메뉴').get_by_role('button',name='전략',exact=True).click()
        expect(page.locator('#menu-strategy')).to_be_visible()
        page.screenshot(path=str(directory/'workspace_menu_desktop.png'),full_page=True)
        page.locator('#menu-strategy a').filter(has_text='S1-v0.2').click()
        expect(page.locator('.research-metrics')).to_be_visible(timeout=15000)
        assert page.locator('.workspace-sidebar nav a').count()==6
        expect(page.locator('#strategy-version-select')).to_have_value('S1-v0.2')
        assert page.locator('#strategy-version-select option').count()==5
        expect(page.locator('.research-metrics article').first).to_contain_text('총 순손익')
        expect(page.locator('.research-metrics article').first).to_contain_text('+26,708,000원')
        page.locator('#strategy-version-select').select_option('S1-v0.6')
        expect(page.locator('.research-strategy-facts')).to_contain_text('6배')
        expect(page.locator('.sidebar-active-strategy')).to_contain_text('S1-v0.6')
        page.locator('#strategy-version-year').select_option('2026')
        expect(page.locator('.research-metrics article').first).to_contain_text('+186,138,500원')
        page.locator('#strategy-version-select').select_option('S1-v0.2')
        expect(page.locator('.research-metrics article').first).to_contain_text('+26,708,000원')
        page.locator('#strategy-version-year').select_option('2026')
        expect(page.locator('.research-metrics article').first).to_contain_text('+51,948,500원')
        expect(page.locator('.research-table th').nth(2)).to_have_text('누적 순손익')
        expect(page.locator('.backtest-equity-chart canvas').first).to_be_visible()
        page.screenshot(path=str(directory/'workspace_analysis_desktop.png'),full_page=False)
        with page.expect_download(timeout=60000) as pending:
            page.get_by_role('button',name='엑셀 다운로드').click()
        output = directory/'main_detail_2026.xlsx'
        pending.value.save_as(output)
        workbook = load_workbook(output,read_only=True,data_only=True)
        assert workbook.worksheets[0].cell(2,6).value == 51948500
        assert sum(row[11] or 0 for row in workbook.worksheets[3].iter_rows(min_row=2,values_only=True)) == 51948500
        page.get_by_role('button',name='매매 로직',exact=True).click()
        assert page.locator('.strategy-logic-document table').count()>=3
        assert 'S11-v0.' not in page.locator('.strategy-logic-document').inner_text()
        page.get_by_role('button',name='성과·일별 손익',exact=True).click()
        page.get_by_role('combobox',name='날짜별 손익 필터').select_option('all')
        page.locator('.research-table tbody tr').filter(has_text='2026-01-12').get_by_role('button').click()
        expect(page.locator('.strategy-trade-chart')).to_be_visible(timeout=15000)
        page.wait_for_load_state('networkidle')
        expect(page.locator('#strategy-trade-inspector')).to_contain_text('2026-01-12')
        page.wait_for_function(f"() => {{ const n=document.querySelector('.strategy-trade-chart'); const s=n?({GET_CHARTS})(n):[]; return s.length===2 && s.every(x=>x.candles.data().length>0); }}", timeout=15000)
        assert not page.locator('#strategy-trade-inspector [role=alert]').count()
        state = page.locator('.strategy-trade-chart').evaluate(f"node=>({GET_CHARTS})(node).map(s=>({{markers:s.markers.markers(),count:s.candles.data().length}}))")
        assert len(state)==2 and all(s['count']>0 for s in state)
        page.locator('.strategy-trade-chart').screenshot(path=str(directory/'workspace_trade_chart.png'))
        page.locator('.workspace-sidebar nav a').filter(has_text='전략 비교').click()
        expect(page.locator('.research-annual-chart')).to_be_visible(timeout=15000)
        assert page.locator('.research-comparison-list input').count()==5
        expect(page.locator('.research-sort button').filter(has_text='최신순')).to_have_attribute('aria-pressed','true')
        assert page.locator('.research-annual-chart > div').count()==20
        page.screenshot(path=str(directory/'workspace_comparison_desktop.png'),full_page=False)
        with page.expect_download(timeout=60000) as pending:
            page.get_by_role('button',name='엑셀 다운로드').click()
        pending.value.save_as(directory/'main_comparison_all.xlsx')
        page.set_viewport_size({'width':390,'height':844})
        page.get_by_role('button',name='왼쪽 메뉴 열기').click()
        expect(page.locator('.workspace-sidebar')).to_have_class('workspace-sidebar is-open')
        page.screenshot(path=str(directory/'workspace_menu_mobile.png'),full_page=False)
        page.locator('.workspace-sidebar nav a').filter(has_text='· 2배').click()
        expect(page.locator('.research-metrics')).to_be_visible(timeout=15000)
        page.screenshot(path=str(directory/'workspace_analysis_mobile.png'),full_page=False)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), 'mobile horizontal overflow'
        page.set_viewport_size({'width':320,'height':780})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), 'small mobile overflow'
        page.get_by_role('navigation',name='주 메뉴').get_by_role('button',name='모의투자',exact=True).click()
        page.locator('#menu-paper a').click()
        expect(page.get_by_role('heading',name='모의투자 운영 현황')).to_be_visible()
        expect(page.locator('.paper-readiness').first).to_be_visible()
        expect(page.locator('.paper-entry-decisions')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), 'paper mobile overflow'
        page.screenshot(path=str(directory/'workspace_paper_mobile.png'),full_page=False)
        page.locator('nav[aria-label="주 메뉴"]').get_by_role('button',name='옵션 차트').click()
        expect(page.locator('#menu-charts a')).to_have_count(1)
        page.locator('#menu-charts').get_by_role('link',name='배수별 만기일 차트(갭보정)').click()
        page.wait_for_load_state('networkidle')
        expect(page.locator('.workspace-sidebar nav a')).to_have_count(1)
        range_filter = page.get_by_role('group',name='배수 범위')
        range_summary = page.locator('.multiple-summary-line')
        expect(range_filter.get_by_role('slider')).to_have_count(2)
        expect(range_summary).to_contain_text('1.5~6배')
        range_filter.get_by_role('checkbox',name='최대',exact=True).uncheck()
        expect(range_summary).to_contain_text('1.5~1000배')
        range_filter.get_by_role('checkbox',name='최대',exact=True).check()
        range_filter.get_by_role('checkbox',name='최소',exact=True).uncheck()
        expect(range_summary).to_contain_text('1~6배')
        range_filter.get_by_role('checkbox',name='최소',exact=True).check()
        expect(range_summary).to_contain_text('1.5~6배')
        expect(page.locator('.multiple-contract-card').first.locator('canvas').first).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), 'option chart mobile overflow'
        assert not errors and not failures,(errors,failures)
        print(json.dumps({'navigation':'desktop/mobile passed','variants':5,'xlsx_pnl_2026':51948500,'charts':len(state),'page_errors':errors,'api_failures':failures}))
        browser.close()


if __name__=='__main__':run()
