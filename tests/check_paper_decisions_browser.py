"""Read-only UI verification with isolated, explicit mock decision history."""
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse,parse_qs

from playwright.sync_api import sync_playwright,expect

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from backend.app.paper_trading.config import PaperSettings,PaperCredentials
from backend.app.paper_trading.diagnostics import explanation
from backend.app.paper_trading.ledger import Ledger
from backend.app.paper_trading.market import Instrument,KST
from backend.app.paper_trading.worker import PaperWorker


def run():
    with tempfile.TemporaryDirectory() as directory:
        ledger=Ledger(Path(directory)/'ledger.sqlite3')
        try:
            worker=PaperWorker(PaperSettings(runtime=Path(directory),autostart=True));worker.ledger=ledger
            worker.clock=lambda:datetime(2026,11,23,9,25,tzinfo=KST)
            worker.note_entry(explanation('MA120_WAIT','갭보정 MA120 상향돌파 대기','반대편 반토막 신호는 발생했지만 가격 종가가 갭보정 MA120을 상향돌파하지 않아 매수하지 않았습니다.'),'B09FMW755')
            worker.clock=lambda:datetime(2026,11,24,10,35,tzinfo=KST)
            worker.authenticated=True;worker.stream_state='connected';worker.status='collecting'
            worker.broker=SimpleNamespace(credentials=PaperCredentials('test','test','12345678','test'))
            worker.universe=[Instrument('B09FMW730','KR4B09FM7304','CALL','g','20261126','test')]
            ledger.save_instruments(worker.universe)
            ledger.begin('filled','20261123','B09FMW730','BUY',1,'.5','.6','below_p0')
            ledger.accepted('filled','001')
            ledger.cumulative_fill('001',1,'.5',2,day='20261123',confirmed_at='2026-11-23T09:12:05+09:00')
            lot=ledger.active_lots()[0]
            ledger.begin('sold','20261123','B09FMW730','SELL',1,'1','.6','TARGET',lot_id=lot['id'])
            ledger.accepted('sold','002')
            ledger.cumulative_fill('002',1,'1',2,day='20261123',confirmed_at='2026-11-23T09:25:05+09:00')
            ledger.begin('unfilled','20261124','B09FMW730','BUY',1,'.5','.6','below_p0')
            ledger.accepted('unfilled','003')
            worker.recovery_state.update(phase='backfill',previousDate='20261123',missing=2)
            worker.note_entry_gates()
            status=worker.snapshot()
            status['marketData']['rest']={'scope':'current_worker','requestsLast60s':23,'totalRequests':72,'minimumIntervalSeconds':1.2,
                                         'rateLimitResponses':1,'lastRateLimitAt':'2026-11-24T00:20:00+00:00','lastError':None,'waiting':0}
            status['marketData']['websocket'].update(reconnects=3,lastDisconnectAt='2026-11-24T01:00:01+00:00',subscribed=26,verifying=2)
            status['marketData']['minuteCheck'].update(checked=41,mismatches=1,repairPending=1,
                lastMismatch={'code':'B09FMW730','count':1,'minutes':[1001],'at':'2026-11-24T01:05:00+00:00'})
            status['marketData']['prefetch'].update(phase='done',previousDate='20261123',processed=250,total=250,ready=226,empty=24,incomplete=0)
            with sync_playwright() as p:
                browser=p.chromium.launch(channel='msedge',headless=True)
                page=browser.new_page(viewport={'width':1440,'height':1000})
                errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                page.route('**/api/paper/status',lambda route:route.fulfill(json=status))
                page.route('**/api/paper/entry-decisions*',lambda route:route.fulfill(json=worker.entry_report(parse_qs(urlparse(route.request.url).query)['date'][0],limit=None)))
                page.route('**/api/paper/trades*',lambda route:route.fulfill(json=worker.trade_report(parse_qs(urlparse(route.request.url).query)['date'][0])))
                page.route_web_socket('**/api/paper/stream',lambda ws:ws.send(json.dumps(status)))
                page.goto('http://127.0.0.1:5173/#paper-trading',wait_until='networkidle')
                panel=page.locator('.paper-entry-decisions')
                expect(panel).to_contain_text('오늘은 만기일이 아님')
                expect(panel.locator('.paper-decision-summary')).to_contain_text('2026-11-24')
                page.get_by_role('combobox',name='로그 날짜').select_option('20261123')
                expect(panel.locator('tbody')).to_contain_text('갭보정 MA120 상향돌파 대기')
                expect(panel.locator('.paper-current-reasons')).to_have_count(0)
                page.get_by_role('combobox',name='로그 날짜').select_option('20261124')
                expect(panel.locator('.paper-current-reasons')).to_contain_text('오늘은 만기일이 아님')
                expect(panel.locator('tbody')).not_to_contain_text('갭보정 MA120 상향돌파 대기')
                trades=page.locator('.paper-trades')
                expect(trades).to_contain_text('이 날짜에 확인된 모의 매수·매도 체결이 없습니다.')
                page.get_by_role('combobox',name='모의투자 거래 날짜').select_option('20261123')
                expect(trades.locator('tbody tr')).to_have_count(2)
                expect(trades.locator('tbody')).to_contain_text('2배 익절')
                expect(trades.locator('.paper-decision-summary')).to_contain_text('124,000원')
                expect(page.locator('.paper-api-status')).to_contain_text('23건')
                live=page.locator('section',has_text='실시간 분봉 검증')
                for text in ('26종목','재연결 3회','체결 확인 중 2종목','불일치 1회','B09FMW730 10:01','250/250종목','REST 대기열 0건'):
                    expect(live).to_contain_text(text)
                for width in (390,320):
                    page.set_viewport_size({'width':width,'height':844})
                    page.wait_for_function("document.querySelector('.workspace-sidebar').getBoundingClientRect().right<=1")
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                    assert panel.evaluate('(n)=>n.getBoundingClientRect().right<=innerWidth')
                    expect(panel.get_by_role('combobox')).to_be_visible()
                    assert trades.evaluate('(n)=>n.getBoundingClientRect().right<=innerWidth')
                    expect(trades.get_by_role('combobox')).to_be_visible()
                    assert live.evaluate('(n)=>n.getBoundingClientRect().right<=innerWidth')
                page.set_viewport_size({'width':390,'height':844})
                live.screenshot(path=str(ROOT/'backend/runtime/paper/live_checks_mobile.png'),animations='disabled')
                panel.screenshot(path=str(ROOT/'backend/runtime/paper/entry_decisions_mobile.png'),animations='disabled')
                trades.screenshot(path=str(ROOT/'backend/runtime/paper/paper_trades_mobile.png'),animations='disabled')
                assert not errors,errors
                print(json.dumps({'mockData':True,'dateSwitch':'passed','confirmedTradesOnly':'passed','currentVsPastReasons':'passed','desktopAndMobile':'passed','pageErrors':errors}))
                browser.close()
        finally:ledger.close()


if __name__=='__main__':run()
