"""Explain the actual no-entry path without changing fills, sizes or entry rules."""
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.paper_trading.broker import BrokerError,OrderUncertain
from backend.app.paper_trading.config import PaperCredentials,PaperSettings
from backend.app.paper_trading.ledger import Ledger
from backend.app.paper_trading.market import Candle,Instrument,KST
from backend.app.paper_trading.strategy import MainSignals
from backend.app.paper_trading.worker import PaperWorker

DAY='20261126';CALL='B09FMW755';PUT='C09FMW755'


def candle(minute,price,day=DAY,volume=100):
    p=D(price);return Candle(day,minute,p,p,p,p,volume)


class FakeBroker:
    credentials=PaperCredentials('paperSECRET','secretSECRET','12345678','privateHTS')
    def __init__(self):self.sent=[];self.rows=[];self.balance_rows=[];self.reject=False;self.uncertain=False
    async def order(self,*args,**kwargs):
        self.sent.append((args,kwargs))
        if self.uncertain:raise OrderUncertain('TRANSPORT')
        if self.reject:raise BrokerError('APBK_TEST',400)
        return str(len(self.sent))
    async def orders(self,day):return self.rows,{}
    async def balance(self):return self.balance_rows,{'ord_psbl_cash':'5000000'}


class EntryDiagnosticsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.runtime=Path(self.temp.name)
        self.ledger=Ledger(self.runtime/'ledger.sqlite3');self.addCleanup(self.ledger.close)
        self.now=datetime(2026,11,26,9,12,tzinfo=KST)
        self.worker=PaperWorker(PaperSettings(runtime=self.runtime,autostart=True))
        self.worker.ledger=self.ledger;self.worker.clock=lambda:self.now
        self.worker.status='running';self.worker.authenticated=True;self.worker.stream_state='connected'
        self.worker.data_ready=True;self.worker.recovery_needed=False;self.worker.available_cash=D(5000000)
        self.worker.broker=FakeBroker()
        self.model('ready')

    def model(self,mode):
        items=[Instrument(CALL,'KR4B09FM7551','CALL','g',DAY,'c'),Instrument(PUT,'KR4C09FM7551','PUT','g',DAY,'p')]
        model=MainSignals(items,DAY)
        for item in items:
            model.add(item.code,candle(900,'.6'));model.prior[item.code]={900:candle(900,'.6','20261125')}
        if mode=='ma':
            model.add(CALL,Candle(DAY,900,D('.6'),D('1.2'),D('.6'),D('1.2'),100))
        model.add(CALL,candle(911,'.8' if mode=='ma' else '.2' if mode=='own' else '.5'))
        model.add(PUT,candle(911,'.5' if mode=='waiting' else '.2'))
        model.freeze();model.evaluate(911)
        self.worker.signals=model;self.worker.universe=items
        self.worker.quotes={CALL:(D('.5'),D('.51'),D('.49'),time.monotonic())}
        return model

    def records(self,reason=None):
        rows=self.worker.entry_report(DAY,limit=None)['records']
        return [r for r in rows if reason is None or r['reason']==reason]

    async def test_no_signal_is_deduplicated_by_minute_and_survives_read_only_restart(self):
        self.model('waiting')
        for _ in range(4):await self.worker.manage_orders(self.now)
        rows=[r for r in self.records('OPPOSITE_SIGNAL_WAIT') if r['code']==CALL]
        self.assertEqual(rows[0]['observations'],1)
        self.now+=timedelta(minutes=1);await self.worker.manage_orders(self.now)
        self.assertEqual([r for r in self.records('OPPOSITE_SIGNAL_WAIT') if r['code']==CALL][0]['observations'],2)
        restart=PaperWorker(PaperSettings(runtime=self.runtime,autostart=False));restart.clock=lambda:self.now
        before=self.ledger.db.execute('SELECT COUNT(*) FROM entry_decisions').fetchone()[0]
        report=restart.entry_report(DAY,limit=None)
        self.assertIn(DAY,report['availableDates']);self.assertTrue(report['recordingAvailable'])
        self.assertEqual(len(report['records']),2);self.assertEqual(self.worker.broker.sent,[])
        self.assertEqual(self.ledger.db.execute('SELECT COUNT(*) FROM entry_decisions').fetchone()[0],before)

    async def test_non_expiry_and_data_wait_are_both_recorded_without_claiming_no_signal(self):
        self.now=datetime(2026,11,24,9,30,tzinfo=KST)
        self.worker.status='collecting';self.worker.data_ready=False;self.worker.recovery_needed=True
        self.worker.recovery_state.update(previousDate='20261123',missing=2)
        self.worker.note_entry_gates()
        report=self.worker.entry_report('20261124')
        reasons={r['reason'] for r in report['records']}
        self.assertIn('NOT_EXPIRY',reasons);self.assertIn('DATA_RECOVERY',reasons)
        self.assertNotIn('OPPOSITE_SIGNAL_WAIT',reasons)
        self.assertEqual(report['summary']['orderRequests'],0)

    async def test_ma_wait_and_own_half_are_explained_using_the_actual_fixed_pair(self):
        self.model('ma');await self.worker.manage_orders(self.now)
        record=next(r for r in self.records('MA120_WAIT') if r['code']==CALL)
        self.assertEqual(record['facts']['pair'],PUT)
        self.assertIn('09:11',record['detail'])
        self.model('own');await self.worker.manage_orders(self.now)
        self.assertTrue(any(r['code']==CALL for r in self.records('OWN_HALVED')))
        self.assertEqual(self.worker.broker.sent,[])

    async def test_missing_stale_and_below_half_quotes_have_distinct_reasons(self):
        self.worker.quotes={};await self.worker.manage_orders(self.now)
        self.worker.quotes={CALL:(D('.5'),D('.51'),D('.49'),time.monotonic()-10)}
        await self.worker.manage_orders(self.now)
        self.worker.quotes={CALL:(D('.19'),D('.2'),D('.18'),time.monotonic())}
        await self.worker.manage_orders(self.now)
        reasons={r['reason'] for r in self.records() if r['code']==CALL}
        self.assertTrue({'NO_LIVE_QUOTE','STALE_QUOTE','PRICE_BELOW_HALF'}<=reasons)
        self.assertEqual(self.worker.broker.sent,[])

    async def test_volume_cash_and_daily_budget_limits_are_explained_without_ordering(self):
        self.worker.available_cash=None;await self.worker.manage_orders(self.now)
        self.worker.available_cash=D(0);await self.worker.manage_orders(self.now)
        self.worker.available_cash=D(1000);await self.worker.manage_orders(self.now)
        self.worker.available_cash=D(5000000)
        self.worker.signals.bars[CALL][911]=candle(911,'.5',volume=9)
        await self.worker.manage_orders(self.now)
        self.worker.signals.bars[CALL][911]=candle(911,'.5',volume=100)
        self.ledger.begin('used',DAY,'B09FMW777','BUY',20,D('1'),D('.6'),'fixture')
        self.ledger.accepted('used','99');self.ledger.cumulative_fill('99',20,'1',2)
        await self.worker.manage_orders(self.now)
        reasons={r['reason'] for r in self.records() if r['code']==CALL}
        self.assertTrue({'CASH_NOT_CONFIRMED','NO_AVAILABLE_CASH','LESS_THAN_ONE_CONTRACT','VOLUME_TOO_LOW','DAILY_BUDGET_USED'}<=reasons)
        self.assertEqual(self.worker.broker.sent,[])

    async def test_accepted_but_unfilled_is_not_reported_as_no_signal_or_as_a_fill(self):
        await self.worker.manage_orders(self.now);await self.worker.manage_orders(self.now)
        report=self.worker.entry_report(DAY)
        self.assertEqual((report['summary']['orderRequests'],report['summary']['filledQuantity']),(1,0))
        self.assertEqual(len(self.worker.broker.sent),1)
        self.assertEqual(self.worker.broker.sent[0][0][:4],(CALL,'BUY',10,D('.51')))
        self.assertTrue(self.records('ORDER_ACCEPTED'));self.assertTrue(self.records('PENDING_BUY'))
        self.assertFalse(self.records('ENTRY_FILLED'))
        self.worker.broker.rows=[{'odno':'1','tot_ccld_qty':'0','qty':'0'}]
        await self.worker.reconcile(DAY)
        self.assertTrue(self.records('ORDER_UNFILLED_CLOSED'))
        self.assertEqual(self.worker.entry_report(DAY)['summary']['cancelledOrders'],1)

    async def test_broker_rejection_records_code_and_does_not_expose_credentials(self):
        self.worker.broker.reject=True;await self.worker.manage_orders(self.now)
        record=self.records('BROKER_REJECTED')[0]
        self.assertIn('APBK_TEST',record['detail'])
        report=self.worker.entry_report(DAY)
        self.assertEqual((report['summary']['rejectedOrders'],report['summary']['filledQuantity']),(1,0))
        text=json.dumps(self.worker.snapshot())
        for private in ('paperSECRET','secretSECRET','12345678','privateHTS'):self.assertNotIn(private,text)

    async def test_rejection_after_acceptance_is_distinct_from_cancellation(self):
        await self.worker.manage_orders(self.now)
        self.worker.broker.rows=[{'odno':'1','tot_ccld_qty':'0','qty':'0','rjct_qty':'10'}]
        await self.worker.reconcile(DAY)
        summary=self.worker.entry_report(DAY)['summary']
        self.assertEqual((summary['rejectedOrders'],summary['cancelledOrders']),(1,0))
        self.assertTrue(self.records('BROKER_REJECTED'));self.assertFalse(self.records('ORDER_UNFILLED_CLOSED'))

    async def test_unconfirmed_request_and_recovered_venue_order_have_separate_causes(self):
        self.worker.broker.uncertain=True;await self.worker.manage_orders(self.now)
        await self.worker.reconcile(DAY)
        self.assertTrue(self.worker.halted)
        self.assertEqual(self.records('ORDER_RESPONSE_UNKNOWN')[0]['facts']['matchingCandidates'],0)
        self.now+=timedelta(seconds=1)
        self.worker.broker.rows=[{'odno':'1','pdno':CALL,'sll_buy_dvsn_cd':'02','ord_qty':'10','ord_idx':'.51',
                                'ord_tmd':'091200','tot_ccld_qty':'0','qty':'10'}]
        await self.worker.reconcile(DAY)
        self.assertFalse(self.worker.halted)
        self.assertTrue(self.records('ORDER_RECOVERED'));self.assertTrue(self.records('ORDER_WORKING'))
        self.assertEqual(len(self.worker.broker.sent),1)
        self.assertEqual(self.worker.entry_report(DAY)['summary']['filledQuantity'],0)

    async def test_partial_fill_details_update_in_the_same_minute_without_inflating_observations(self):
        await self.worker.manage_orders(self.now)
        for qty in (1,3):
            self.now+=timedelta(seconds=1)
            self.worker.broker.rows=[{'odno':'1','tot_ccld_qty':str(qty),'avg_idx':'.51','qty':str(10-qty)}]
            self.worker.broker.balance_rows=[{'shtn_pdno':CALL,'cblc_qty':str(qty)}]
            await self.worker.reconcile(DAY)
        record=self.records('ENTRY_FILLED')[0]
        self.assertEqual(record['facts']['filledQuantity'],3);self.assertEqual(record['observations'],1)
        self.assertEqual(self.worker.entry_report(DAY)['summary']['filledQuantity'],3)

    async def test_history_without_diagnostics_is_read_only_and_does_not_invent_a_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'ledger.sqlite3'
            db=sqlite3.connect(path)
            db.executescript("CREATE TABLE orders(day TEXT,side TEXT,status TEXT,filled INTEGER);INSERT INTO orders VALUES('20261125','BUY','REJECTED',0);")
            db.commit();db.close()
            history=PaperWorker(PaperSettings(runtime=Path(directory),autostart=False));history.clock=lambda:self.now
            report=history.entry_report('20261125')
            self.assertEqual(report['records'],[]);self.assertEqual(report['currentReasons'],[])
            self.assertFalse(report['recordingAvailable']);self.assertEqual(report['summary']['rejectedOrders'],1)
            self.assertIn('20261125',report['availableDates'])
            db=sqlite3.connect(path)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='entry_decisions'").fetchone()[0],0)
            db.close()

    async def test_history_route_validates_calendar_date_and_returns_all_saved_causes(self):
        from backend.app.main import app
        self.model('waiting');await self.worker.manage_orders(self.now)
        data=self.worker.entry_report(DAY,limit=None)
        calls=[]
        def report(day=None,limit=150):calls.append((day,limit));return data
        with patch.object(app.state,'paper_worker',SimpleNamespace(entry_report=report),create=True):
            client=TestClient(app)
            result=client.get('/api/paper/entry-decisions',params={'date':DAY})
            self.assertEqual(result.status_code,200);self.assertEqual(len(result.json()['records']),2)
            self.assertEqual(calls,[(DAY,None)])
            self.assertEqual(client.get('/api/paper/entry-decisions?date=20260230').status_code,400)
            self.assertEqual(client.get('/api/paper/entry-decisions?date=invalid').status_code,422)


if __name__=='__main__':unittest.main()
