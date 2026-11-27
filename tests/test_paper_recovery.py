"""Interruptions must preserve real fills and rebuild exact-date, daytime signals."""
import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime,timedelta
from unittest.mock import patch
from decimal import Decimal as D
from pathlib import Path

import httpx

from backend.app.paper_trading.broker import BrokerError,PaperBroker,OrderUncertain
from backend.app.paper_trading.config import PaperCredentials,PaperSettings
from backend.app.paper_trading.ledger import Ledger
from backend.app.paper_trading.market import Candle,Instrument,KST,TickBars,history_batch,HistoryError
from backend.app.paper_trading.recovery import DataRecovery
from backend.app.paper_trading.worker import PaperWorker


CODE='B09FMW755'
OTHER='C09FMW755'
DAY='20261126'


def minute_row(minute,price='.5',day=DAY,volume=100):
    return {'stck_bsop_date':day,'stck_cntg_hour':f'{minute:04d}00','futs_oprc':price,
            'futs_hgpr':price,'futs_lwpr':price,'futs_prpr':price,'cntg_vol':str(volume)}


def bar(minute,price='.5',day=DAY):
    p=D(price);return Candle(day,minute,p,p,p,p,100)


class RecoveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.runtime=Path(self.temp.name)
        self.ledger=Ledger(self.runtime/'db');self.addCleanup(self.ledger.close)
        self.now=datetime(2026,11,26,9,20,tzinfo=KST)
        self.worker=PaperWorker(PaperSettings(runtime=self.runtime,autostart=False))
        self.worker.clock=lambda:self.now;self.worker.ledger=self.ledger

    async def test_paging_resume_is_durable_and_completed_prior_is_not_downloaded_again(self):
        calls=[]
        class First:
            async def minute_bars(self,code,day,hour,past):
                calls.append(hour)
                if len(calls)==1:return [minute_row(918),minute_row(917)]
                raise BrokerError('TRANSPORT')
        recovery=DataRecovery(First(),self.ledger,lambda:self.now)
        with self.assertRaises(BrokerError):await recovery.ensure(CODE,DAY,self.now)
        self.assertEqual(sorted(self.ledger.candles(CODE,DAY)),[917,918])
        checkpoint=self.ledger.coverage(CODE,DAY)
        self.assertFalse(checkpoint['complete']);self.assertEqual(checkpoint['cursor'],'091659')
        self.ledger.close();self.ledger=Ledger(self.runtime/'db');self.worker.ledger=self.ledger
        self.addCleanup(self.ledger.close)
        resumed=[]
        class Next:
            async def minute_bars(self,code,day,hour,past):
                resumed.append(hour)
                return [minute_row(916),minute_row(900)]
        recovery=DataRecovery(Next(),self.ledger,lambda:self.now)
        self.assertTrue(await recovery.ensure(CODE,DAY,self.now))
        self.assertEqual(resumed,['091659'])
        self.assertTrue(self.ledger.coverage(CODE,DAY)['complete'])
        self.assertTrue(await recovery.ensure(CODE,DAY,self.now));self.assertEqual(len(resumed),1)

    async def test_only_missing_recent_minutes_are_requested_after_restart(self):
        self.ledger.save_candle(CODE,bar(900))
        self.ledger.save_coverage(CODE,DAY,{'through':910,'complete':True,'cursor':None,'base':None,'checkedAt':self.now.isoformat()})
        calls=[]
        class Broker:
            async def minute_bars(self,code,day,hour,past):
                calls.append((day,hour,past))
                return [minute_row(919),minute_row(910),minute_row(900)]
        recovery=DataRecovery(Broker(),self.ledger,lambda:self.now)
        self.assertTrue(await recovery.ensure(CODE,DAY,self.now))
        self.assertEqual(sorted(self.ledger.candles(CODE,DAY)),[900,910,919])
        self.assertEqual(self.ledger.coverage(CODE,DAY)['through'],919)
        self.assertEqual(len(calls),1)

    async def test_previous_day_uses_market_dates_and_ignores_older_cached_option(self):
        self.ledger.save_candle(CODE,bar(900,day='20261104'))
        class Broker:
            calendar_code='A01612';calls=0
            async def trading_days(self,code,start,end):
                self.calls+=1;return ['20261104','20261105','20261106']
        broker=Broker();recovery=DataRecovery(broker,self.ledger)
        self.assertEqual(await recovery.previous_session('20261109'),'20261106')
        self.assertEqual(await DataRecovery(broker,self.ledger).previous_session('20261109'),'20261106')
        self.assertEqual(broker.calls,1)

    async def test_previous_minutes_use_past_mode_and_never_replace_with_an_older_day(self):
        calls=[]
        class Broker:
            async def minute_bars(self,code,day,hour,past):
                calls.append((day,past));return [minute_row(1519,day='20261124')]
        recovery=DataRecovery(Broker(),self.ledger,lambda:self.now)
        self.assertFalse(await recovery.previous_minutes(CODE,'20261125'))
        self.assertEqual(calls,[('20261125','Y')]);self.assertEqual(self.ledger.candles(CODE,'20261125'),{})
        self.assertEqual(self.ledger.candles(CODE,'20261124'),{})

    async def test_empty_previous_data_is_retried_after_backoff(self):
        class Broker:
            calls=0
            async def minute_bars(self,*args):
                self.calls+=1
                return [] if self.calls==1 else [minute_row(900,day='20261125')]
        broker=Broker();recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        self.assertFalse(await recovery.previous_minutes(CODE,'20261125'))
        self.assertFalse(await recovery.previous_minutes(CODE,'20261125'));self.assertEqual(broker.calls,1)
        self.now+=timedelta(seconds=61)
        self.assertTrue(await recovery.previous_minutes(CODE,'20261125'));self.assertEqual(broker.calls,2)

    async def test_page_limit_and_invalid_ohlc_do_not_mark_data_complete(self):
        class Endless:
            calls=0
            async def minute_bars(self,*args):
                self.calls+=1;return [minute_row(918 if self.calls==1 else 917)]
        result=await history_batch(Endless(),CODE,DAY,self.now,max_pages=1)
        self.assertFalse(result.complete);self.assertEqual(result.reason,'PAGE_LIMIT')
        class Broken:
            async def minute_bars(self,*args):
                row=minute_row(910);row['futs_lwpr']='1';return [row]
        with self.assertRaises(HistoryError):await DataRecovery(Broken(),self.ledger).ensure(CODE,DAY,self.now)
        self.assertIsNone(self.ledger.coverage(CODE,DAY))

    async def test_open_and_night_minutes_are_not_used_even_when_raw_response_contains_them(self):
        class Broker:
            async def minute_bars(self,*args):return [minute_row(920),minute_row(919),minute_row(845),minute_row(300)]
        result=await history_batch(Broker(),CODE,DAY,self.now)
        self.assertTrue(result.complete);self.assertEqual([b.minute for b in result.candles],[919])

    async def test_unknown_post_is_recovered_without_a_second_order(self):
        self.ledger.begin('intent',DAY,CODE,'BUY',1,D('.5'),D('.6'),'below_p0',submitted_at=self.now.replace(minute=12,second=0).isoformat())
        self.ledger.state('intent','UNKNOWN')
        class Broker:
            calls=0
            async def orders(self,day):
                return [{'odno':'0007','pdno':CODE,'sll_buy_dvsn_cd':'02','ord_qty':'1','ord_idx':'.5',
                         'ord_tmd':'091201','tot_ccld_qty':'1','avg_idx':'.5','qty':'0'}],{}
            async def balance(self):return [{'shtn_pdno':CODE,'cblc_qty':'1'}],{'ord_psbl_cash':'5000000'}
            async def order(self,*args,**kw):self.calls+=1;raise AssertionError('never resend')
        self.worker.broker=Broker()
        await self.worker.reconcile(DAY);await self.worker.reconcile(DAY)
        self.assertFalse(self.worker.halted);self.assertEqual(self.worker.broker.calls,0)
        self.assertEqual(self.ledger.summary()['filledQuantity'],1)
        self.assertEqual(D(self.ledger.active_lots()[0]['target']),D('1'))

    async def test_two_identical_unknown_candidates_remain_unresolved(self):
        self.ledger.begin('intent',DAY,CODE,'BUY',1,D('.5'),D('.6'),'below_p0',submitted_at=self.now.replace(minute=12,second=0).isoformat())
        class Broker:
            async def orders(self,day):
                base={'pdno':CODE,'sll_buy_dvsn_cd':'02','ord_qty':'1','ord_idx':'.5','ord_tmd':'091201'}
                return [{**base,'odno':'7'},{**base,'odno':'8'}],{}
            async def balance(self):return [],{'ord_psbl_cash':'5000000'}
        self.worker.broker=Broker();await self.worker.reconcile(DAY)
        self.assertTrue(self.worker.halted);self.assertIsNone(self.ledger.pending()[0]['broker_id'])
        self.assertEqual(self.ledger.summary()['orders'],1)

    async def test_previous_date_orders_and_reused_numbers_are_reconciled_separately(self):
        self.ledger.begin('old','20261125',CODE,'BUY',1,D('.5'),D('.6'),'below_p0',multiple=6)
        self.ledger.accepted('old','1')
        self.ledger.begin('new',DAY,CODE,'BUY',1,D('.5'),D('.6'),'below_p0',multiple=2)
        self.ledger.accepted('new','1')
        calls=[]
        class Broker:
            async def orders(self,day):calls.append(day);return [{'odno':'1','tot_ccld_qty':'1','avg_idx':'.5','qty':'0'}],{}
            async def balance(self):return [{'shtn_pdno':CODE,'cblc_qty':'2'}],{'ord_psbl_cash':'5000000'}
        self.worker.broker=Broker();await self.worker.reconcile(DAY)
        self.assertEqual(calls,['20261125',DAY]);self.assertTrue(self.worker.halted)  # Old expiry exposure needs settlement confirmation.
        self.assertEqual({D(x['target']) for x in self.ledger.active_lots()},{D('3'),D('1')})
        with self.assertRaises(ValueError):self.ledger.cumulative_fill('1',1,'.5',2)

    async def test_old_order_is_not_cancelled_using_a_number_that_could_be_reused_today(self):
        self.ledger.begin('old','20261125',CODE,'BUY',1,D('.5'),D('.6'),'below_p0')
        self.ledger.accepted('old','1')
        class Broker:
            cancelled=[]
            async def cancel(self,number):self.cancelled.append(number)
            async def orders(self,day):
                return ([{'odno':'1','tot_ccld_qty':'0','qty':'0'}] if day=='20261125' else []),{}
            async def balance(self):return [],{'ord_psbl_cash':'5000000'}
        self.worker.broker=Broker()
        await self.worker.cancel_pending_entries(self.now)
        self.assertEqual(self.worker.broker.cancelled,[])
        self.assertTrue(self.worker.halted)
        await self.worker.reconcile(DAY)
        self.assertFalse(self.worker.halted);self.assertEqual(self.ledger.pending(),[])

    async def test_crash_between_lot_and_cumulative_update_rolls_back_both(self):
        self.ledger.begin('B',DAY,CODE,'BUY',1,D('.5'),D('.6'),'below_p0');self.ledger.accepted('B','1')
        self.ledger.db.executescript("CREATE TRIGGER fail_fill BEFORE UPDATE OF filled ON orders BEGIN SELECT RAISE(ABORT,'interrupted'); END;")
        with self.assertRaises(Exception):self.ledger.cumulative_fill('1',1,'.5',2,day=DAY)
        self.assertEqual(self.ledger.active_lots(),[]);self.assertEqual(self.ledger.pending()[0]['filled'],0)
        self.ledger.db.execute('DROP TRIGGER fail_fill');self.ledger.db.commit()
        self.ledger.cumulative_fill('1',1,'.5',2,day=DAY)
        self.assertEqual(self.ledger.summary()['filledQuantity'],1)
        self.assertEqual(self.ledger.summary()['openQuantity'],1)

    async def test_reconstruction_preserves_signal_and_applies_an_own_half_seen_during_outage(self):
        items=[Instrument(CODE,'KR4B09FM7551','CALL','g',DAY,'c'),Instrument(OTHER,'KR4C09FM7551','PUT','g',DAY,'p')]
        self.worker.universe=items;self.worker.prior_date='20261125'
        for code in (CODE,OTHER):
            self.ledger.save_candle(code,bar(900,'.6','20261125'));self.ledger.save_candle(code,bar(900,'.6'))
        self.ledger.save_candle(CODE,bar(911,'.5'));self.ledger.save_candle(OTHER,bar(911,'.2'))
        self.worker.rebuild_signals(self.now.replace(minute=12))
        self.assertEqual(self.worker.signals.ready(912),[CODE])
        self.ledger.save_candle(CODE,bar(913,'.2'))
        self.worker.rebuild_signals(self.now.replace(minute=14))
        self.assertEqual(self.worker.signals.ready(914),[])
        self.assertEqual(self.ledger.signal_contexts(DAY)[CODE]['signal'],911)
        self.assertEqual(self.ledger.summary()['orders'],0)

    async def test_gap_stop_is_market_order_at_resume_and_latched_through_cancel(self):
        self.ledger.begin('B',DAY,CODE,'BUY',1,D('.6'),D('.5'),'ma120')
        self.ledger.accepted('B','1');self.ledger.cumulative_fill('1',1,'.6',2)
        lot=self.ledger.active_lots()[0]
        self.ledger.set_meta('monitored:'+str(lot['id']),self.now.replace(minute=12).isoformat())
        self.ledger.save_candle(CODE,bar(913,'.03'))
        self.worker.recover_stops(self.now)
        self.worker.quotes[CODE]=(D('.6'),D('.61'),D('.59'),time.monotonic())
        class Broker:
            calls=[]
            async def order(self,*args,**kw):self.calls.append((args,kw));return '2'
        self.worker.broker=Broker()
        await self.worker.manage_exits(self.now);await self.worker.manage_exits(self.now)
        self.assertEqual(len(self.worker.broker.calls),1)
        self.assertTrue(self.worker.broker.calls[0][1]['market'])
        self.assertEqual(self.ledger.pending()[0]['reason'],'RECOVERED_STOP')

    async def test_packet_loss_marks_the_minute_partial_and_requires_backfill(self):
        bars=TickBars();t=self.now.replace(minute=0,second=0)
        bars.push(CODE,t,D('.5'),1,10)
        bars.push(CODE,t.replace(minute=1),D('.5'),1,11)
        bars.push(CODE,t.replace(minute=1,second=20),D('.6'),1,15)
        self.assertTrue(bars.needs_repair)
        last=bars.push(CODE,t.replace(minute=2),D('.5'),1,16)
        self.assertFalse(last.complete)

    async def test_session_recovery_finishes_before_any_order_and_uses_current_quote(self):
        self.now=self.now.replace(minute=12,second=0)
        items=[Instrument(CODE,'KR4B09FM7551','CALL','g',DAY,'c'),Instrument(OTHER,'KR4C09FM7551','PUT','g',DAY,'p')]
        worker=self.worker
        class Broker:
            submitted=[]
            async def orders(self,day):return [],{}
            async def balance(self):return [],{'ord_psbl_cash':'5000000'}
            async def order(self,*args,**kwargs):
                self.submitted.append((args,kwargs,worker.data_ready,worker.stream_state))
                worker.stop_event.set();return '1'
        class Recovery:
            async def previous_session(self,day):return '20261125'
            async def ensure(self,code,day,now):
                worker.ledger.save_candle(code,bar(900,'.6'))
                if now.minute>=12:worker.ledger.save_candle(code,bar(911,'.5' if code==CODE else '.2'))
                return True
            async def previous_minutes(self,code,day):worker.ledger.save_candle(code,bar(900,'.6',day));return True
        class Stream:
            def __init__(self,broker,on_tick,on_notice,on_state):self.tick=on_tick;self.state=on_state;self.connections=0
            async def emit(self,codes):
                for code in codes:await self.tick(code,worker.clock(),D('.5'),1,1,D('.51'),D('.49'))
            def update(self,codes):
                # In-place subscription changes keep the connection; new codes start ticking.
                self.pending=asyncio.ensure_future(self.emit(codes))
            async def run(self,codes,stop):
                self.connections+=1;self.state('connected')
                await self.emit(codes)
                await stop.wait()
        async def master(broker):return items
        worker.broker=Broker();worker.recovery=Recovery()
        try:
            with patch('backend.app.paper_trading.worker.weekly_master',side_effect=master),patch('backend.app.paper_trading.worker.PaperStream',Stream):
                await asyncio.wait_for(worker.session(),3)
            self.assertEqual(len(worker.broker.submitted),1)
            args,kwargs,ready,state=worker.broker.submitted[0]
            self.assertTrue(ready);self.assertEqual(state,'connected')
            self.assertEqual(args[:4],(CODE,'BUY',10,D('.51')))
            self.assertEqual(self.ledger.summary()['filledQuantity'],0)
        finally:await worker.stop_tasks()

    async def test_temporarily_unavailable_ledger_is_retried_without_deleting_it(self):
        worker=PaperWorker(PaperSettings(runtime=self.runtime,autostart=False))
        class Broker:
            def __init__(self,*args):pass
            async def authenticate(self):worker.stop_event.set();raise BrokerError('TEST_STOP')
            async def close(self):pass
        worker.broker_factory=Broker
        async def short_wait(seconds):await asyncio.sleep(0)
        worker.wait=short_wait
        try:
            with patch('backend.app.paper_trading.worker.Ledger',side_effect=[sqlite3.OperationalError('locked'),self.ledger]) as constructor,patch('backend.app.paper_trading.worker.PaperCredentials.load',return_value=PaperCredentials('paper','secret','12345678','user')):
                await worker.run()
            self.assertEqual(constructor.call_count,2)
            self.assertIn('LEDGER_RETRY',[event['code'] for event in worker.events])
            self.assertEqual(self.ledger.summary()['orders'],0)
        finally:await worker.close()


class TokenRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_expired_token_get_refreshes_but_a_post_is_not_resent(self):
        with tempfile.TemporaryDirectory() as directory:
            requests=[]
            broker=None
            def handler(request):
                requests.append(request);broker.last_call=-100
                if request.url.path=='/oauth2/tokenP':return httpx.Response(200,json={'access_token':'new-token','expires_in':86400})
                if request.headers.get('authorization')=='Bearer old-token':return httpx.Response(401,json={'msg_cd':'EGW00123'})
                return httpx.Response(200,json={'rt_cd':'0','output1':{}})
            broker=PaperBroker(PaperCredentials('paper','secret','12345678','user'),Path(directory),httpx.MockTransport(handler))
            try:
                broker.token='old-token';broker.expires_at=time.time()+3600
                await broker.quote(CODE)
                self.assertEqual([r.method for r in requests],['GET','POST','GET'])
                self.assertEqual(requests[-1].headers['authorization'],'Bearer new-token')
            finally:await broker.close()


if __name__=='__main__':unittest.main()
