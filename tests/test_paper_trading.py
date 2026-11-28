"""Sandbox boundaries, secret handling, causal signals, order persistence and lifecycle."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app.paper_trading.broker import PaperBroker, BrokerError, OrderUncertain
from backend.app.paper_trading.config import PaperCredentials, PaperSettings, ConfigError
from backend.app.paper_trading.ledger import Ledger
from backend.app.paper_trading.market import Candle, Instrument, TickBars, KST
from backend.app.paper_trading.strategy import MainSignals
from backend.app.paper_trading.stream import PaperStream, decrypt_notice
from backend.app.paper_trading.worker import PaperWorker, WorkerLock


def candle(minute,price,day='20261126',volume=100):
    p=D(str(price));return Candle(day,minute,p,p,p,p,volume)


class CredentialsTest(unittest.TestCase):
    def test_current_file_format_and_real_fields_never_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'keys.text'
            p.write_text('{\nID: demo-user\nPW: ignored-password\n모의투자계좌: 12345678-03\nreal_appkey: DO-NOT-USE\nreal_appsecret: NOT-THIS\nimitation_appkey: paper-key\nimitation_appsecret: paper-secret\n}',encoding='utf-8')
            c=PaperCredentials.load(p)
            self.assertEqual((c.appkey,c.appsecret,c.cano,c.htsid,c.product),('paper-key','paper-secret','12345678','demo-user','03'))
            self.assertNotIn('paper-secret',repr(c));self.assertNotIn('12345678',repr(c))
            p.write_text('{ bad : secret-value }',encoding='utf-8')
            with self.assertRaises(ConfigError) as error:PaperCredentials.load(p)
            self.assertNotIn('secret-value',str(error.exception))

    def test_only_stock_account_or_real_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'keys'
            for values in ({'real_appkey':'real','real_appsecret':'real'}, {'imitation_appkey':'p','imitation_appsecret':'s','imitation_cano':'1234567801'}):
                p.write_text(json.dumps(values),encoding='utf-8')
                with self.assertRaises(ConfigError):PaperCredentials.load(p)


class BrokerTest(unittest.IsolatedAsyncioTestCase):
    async def test_requests_only_sandbox_and_mutations_never_retry(self):
        requests=[]
        def handler(request):
            requests.append(request)
            if request.url.path=='/oauth2/tokenP':return httpx.Response(200,json={'access_token':'test-token','expires_in':86400})
            if request.url.path.endswith('/order'):raise httpx.ReadTimeout('request details must not escape',request=request)
            return httpx.Response(200,json={'rt_cd':'0','output':{}})
        with tempfile.TemporaryDirectory() as directory:
            broker=PaperBroker(PaperCredentials('paper','secret','12345678','user'),Path(directory),httpx.MockTransport(handler))
            broker.last_call=-100
            await broker.authenticate()
            with self.assertRaises(OrderUncertain):await broker.order('B09FMW755','BUY',1,D('.4'))
            self.assertEqual(sum(r.url.path.endswith('/order') for r in requests),1)
            self.assertTrue(all(r.url.host=='openapivts.koreainvestment.com' and r.url.port==29443 for r in requests))
            with self.assertRaises(BrokerError):await broker.call('/uapi/domestic-futureoption/v1/trading/order','TTTO1101U',data={})
            with self.assertRaises(BrokerError):await broker._http('GET','https://openapi.koreainvestment.com:9443')
            await broker.close()


class LedgerTest(unittest.TestCase):
    def test_partial_fills_deduplicate_persist_and_preserve_the_selected_multiple(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'ledger.db';ledger=Ledger(path)
            self.assertTrue(ledger.begin('B','20261126','B09FMW755','BUY',2,D('.5'),D('.6'),'signal',multiple=6))
            self.assertFalse(ledger.begin('B','20261126','B09FMW755','BUY',2,D('.5'),D('.6'),'signal'))
            ledger.accepted('B','101')
            self.assertEqual(ledger.summary()['filledQuantity'],0)
            ledger.cumulative_fill('101',1,D('.4'),2)
            self.assertFalse(ledger.cumulative_fill('101',1,D('.4'),2))
            ledger.cumulative_fill('101',2,D('.45'),2)
            lots=ledger.active_lots()
            self.assertEqual([D(x['buy']) for x in lots],[D('.4'),D('.5')])
            self.assertEqual([D(x['target']) for x in lots],[D('2.4'),D('3')])
            self.assertEqual(ledger.summary()['openQuantity'],2)
            ledger.begin('S','20261126','B09FMW755','SELL',1,D('2.4'),D('.6'),'TARGET',lots[0]['id'])
            ledger.accepted('S','102');ledger.cumulative_fill('102',1,D('2.4'),6)
            self.assertEqual(ledger.summary()['realizedPnl'],499000)
            ledger.bind('account-hash');ledger.close();ledger=Ledger(path)
            self.assertEqual(ledger.summary()['openQuantity'],1)
            context={'pair':'C09FMW755','signal':911,'branch':'ma120','activation':913,'p0':'.6'}
            self.assertTrue(ledger.save_signal('20261126','B09FMW755',context))
            self.assertFalse(ledger.save_signal('20261126','B09FMW755',context))
            with self.assertRaises(ValueError):ledger.bind('different-account')
            ledger.close()

    def test_unknown_orders_reserve_budget_and_cancellation_releases_only_after_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Ledger(Path(directory)/'db')
            ledger.begin('B','20261126','B09FMW755','BUY',10,D('.4'),D('.6'),'signal')
            ledger.state('B','UNKNOWN');self.assertEqual(ledger.budget_used('20261126'),D(1005000))
            ledger.accepted('B','1');ledger.state('B','CANCEL_PENDING')
            self.assertEqual(ledger.budget_used('20261126'),D(1005000))
            ledger.cumulative_fill('1',0,0,2,terminal=True)
            self.assertEqual(ledger.budget_used('20261126'),0)
            ledger.close()


class SignalsTest(unittest.TestCase):
    def test_price_cross_uses_gap_adjusted_ma_and_completed_activation(self):
        items=[Instrument('B09FMW755','KR4B09FM7551','CALL','g','20261126','c'),Instrument('C09FMW755','KR4C09FM7551','PUT','g','20261126','p')]
        model=MainSignals(items,'20261126')
        for item in items:
            model.prior[item.code]={900:candle(900,'2','20261125')}
            model.add(item.code,candle(900,'.6'))
        model.add(items[0].code,Candle('20261126',900,D('.6'),D('1.2'),D('.6'),D('1.2'),100))
        model.add(items[0].code,candle(911,'.8'));model.add(items[1].code,candle(911,'.2'))
        model.freeze();model.evaluate(911)
        self.assertIsNone(model.plans[items[0].code]['activation'])
        model.add(items[0].code,candle(912,'.5'));model.evaluate(912)
        model.add(items[0].code,candle(913,'.9'));model.evaluate(913)
        self.assertEqual(model.plans[items[0].code]['branch'],'ma120')
        self.assertEqual(model.plans[items[0].code]['activation'],913)
        self.assertEqual(model.ready(913),[]);self.assertEqual(model.ready(914),[items[0].code])
        model.add(items[0].code,candle(1000,'10'))
        self.assertTrue(model.cross(items[0].code,913))

    def test_signal_is_completed_close_pair_and_orders_follow_the_activation(self):
        instruments=[Instrument('B09FMW755','KR4B09FM7551','CALL','group','20261126','call'),Instrument('C09FMW755','KR4C09FM7551','PUT','group','20261126','put')]
        model=MainSignals(instruments,'20261126')
        for item in instruments:
            model.add(item.code,candle(900,'.6'))
            model.prior[item.code]={900:candle(900,'.6','20261125')}
        model.add(instruments[0].code,candle(911,'.5'));model.add(instruments[1].code,candle(911,'.2'))
        model.freeze();model.evaluate(911)
        self.assertEqual(model.ready(911),[])
        self.assertEqual(model.ready(912),[instruments[0].code])
        self.assertEqual(model.plans[instruments[0].code]['pair'],instruments[1].code)
        model.add(instruments[0].code,candle(913,'.2'));model.evaluate(913)
        self.assertEqual(model.ready(914),[])

    def test_partial_opening_minutes_night_and_duplicate_ticks_are_not_actual_candles(self):
        bars=TickBars();code='B09FMW755';t=datetime(2026,11,26,9,0,30,tzinfo=KST)
        self.assertIsNone(bars.push(code,t,D('.5'),1,1))
        first=bars.push(code,t.replace(minute=1),D('.6'),1,2)
        self.assertFalse(first.valid())
        self.assertIsNone(bars.push(code,t.replace(minute=1),D('.6'),1,2))
        completed=bars.push(code,t.replace(minute=2),D('.7'),1,3)
        self.assertTrue(completed.valid());self.assertEqual(completed.minute,901)
        self.assertIsNone(bars.push(code,t.replace(hour=8,minute=45),D('.1'),1,10))


class StreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_all_subscription_acks_required_and_tick_fields_match_provider(self):
        events=[];ticks=[];notices=[];stop=asyncio.Event()
        code='B09FMW755';row=['0']*58
        row[0]=code;row[1]='091200';row[2]='.5';row[9]='3';row[10]='103';row[41]='.51';row[42]='.49'
        frames=[json.dumps({'header':{'tr_id':tr,'tr_key':key},'body':{'rt_cd':'0'}}) for tr,key in [('H0IOCNT0',code),('H0IFCNI9','user')]]
        frames.append('0|H0IOCNT0|1|'+'^'.join(row))
        class FakeSocket:
            async def send(self,value):pass
            async def recv(self):return frames.pop(0)
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
        class FakeBroker:
            credentials=PaperCredentials('p','s','12345678','user')
            async def approval(self):return 'approval'
        async def on_tick(*args):ticks.append(args);stop.set()
        async def on_notice(*args):notices.append(args)
        with patch('backend.app.paper_trading.stream.websockets.connect',return_value=FakeSocket()):
            await PaperStream(FakeBroker(),on_tick,on_notice,events.append).run([code],stop)
        self.assertEqual(events[:3],['connecting','subscription_ack','connected'])
        self.assertEqual(ticks[0][0],code);self.assertEqual(ticks[0][2:],(D('.5'),3,103,D('.51'),D('.49')))
        self.assertEqual(notices,[])
        with self.assertRaises(ValueError):await PaperStream(FakeBroker(),on_tick,on_notice,events.append).run(['x']*40,stop)

    async def test_notice_decryption_does_not_require_a_production_key(self):
        import base64
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
        key='0'*32;iv='1'*16;plain=b'private-account^paper-order^fill'
        pad=padding.PKCS7(128).padder();padded=pad.update(plain)+pad.finalize()
        encrypt=Cipher(algorithms.AES(key.encode()),modes.CBC(iv.encode())).encryptor()
        data=base64.b64encode(encrypt.update(padded)+encrypt.finalize()).decode()
        self.assertEqual(decrypt_notice(data,key,iv),plain.decode())


class WorkerTest(unittest.IsolatedAsyncioTestCase):
    async def test_known_positions_remain_managed_during_history_warmup(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime=Path(directory);worker=PaperWorker(PaperSettings(runtime=runtime,autostart=False))
            now=datetime(2026,11,26,9,13,tzinfo=KST);worker.clock=lambda:now
            worker.ledger=Ledger(runtime/'db');worker.last_reconcile=time.monotonic()
            worker.ledger.begin('B','20261126','B09FMW755','BUY',1,D('.6'),D('.5'),'ma120')
            worker.ledger.accepted('B','1');worker.ledger.cumulative_fill('1',1,'.6',2)
            worker.universe=[Instrument('B09FMW755','KR4B09FM7551','CALL','g','20261126','call')]
            class FakeBroker:
                submitted=[]
                async def order(self,*args,**kwargs):self.submitted.append((args,kwargs));return '2'
            worker.broker=FakeBroker()
            class FakeRecovery:
                async def previous_session(self,day):return '20261125'
                async def ensure(self,*args,**kwargs):
                    worker.quotes['B09FMW755']=(D('.04'),D('.05'),D('.03'),time.monotonic())
                    await worker.wait(.1);return True
                async def previous_minutes(self,*args):return True
            worker.recovery=FakeRecovery();worker.signals=MainSignals(worker.universe,'20261126')
            monitor=asyncio.create_task(worker.watch_positions('20261126'))
            try:
                await worker.warmup('20261126')
            finally:
                monitor.cancel()
                try:await monitor
                except asyncio.CancelledError:pass
            self.assertEqual(len(worker.broker.submitted),1)
            self.assertTrue(worker.broker.submitted[0][1]['market'])
            self.assertEqual(worker.ledger.pending()[0]['reason'],'STOP')
            worker.ledger.close()

    async def test_fill_reconciliation_budget_target_and_duplicate_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime=Path(directory);worker=PaperWorker(PaperSettings(runtime=runtime,autostart=False))
            now=datetime(2026,11,26,9,12,tzinfo=KST);worker.clock=lambda:now
            worker.ledger=Ledger(runtime/'ledger.db');worker.available_cash=D(5000000)
            class Fake:
                credentials=PaperCredentials('paper','secret','12345678','user')
                rows=[];holdings=[];submitted=[]
                async def order(self,code,side,qty,price,market=False):
                    self.submitted.append((side,qty,price,market));return str(len(self.submitted))
                async def orders(self,day):return self.rows,{}
                async def balance(self):return self.holdings,{'ord_psbl_cash':'5000000'}
            worker.broker=Fake()
            instruments=[Instrument('B09FMW755','KR4B09FM7551','CALL','g','20261126','call')]
            worker.signals=MainSignals(instruments,'20261126')
            worker.signals.p0={'B09FMW755':D('.6')};worker.signals.blocked=''
            worker.signals.plans={'B09FMW755':{'activation':911,'branch':'below_p0','pair':'C09FMW755'}}
            worker.signals.add('B09FMW755',candle(911,'.49',volume=35))
            worker.quotes['B09FMW755']=(D('.49'),D('.50'),D('.48'),time.monotonic())
            await worker.manage_orders(now);await worker.manage_orders(now)
            self.assertEqual(worker.broker.submitted,[('BUY',3,D('.50'),False)])
            self.assertEqual(worker.ledger.summary()['filledQuantity'],0)
            worker.broker.rows=[{'odno':'1','tot_ccld_qty':'3','avg_idx':'.5','qty':'0'}]
            worker.broker.holdings=[{'shtn_pdno':'B09FMW755','cblc_qty':'3','sll_buy_dvsn_name':'매수'}]
            await worker.reconcile('20261126');await worker.reconcile('20261126')
            self.assertFalse(worker.halted);self.assertEqual(worker.ledger.summary()['filledQuantity'],3)
            self.assertEqual(worker.ledger.active_lots()[0]['stop'],None)
            now=now.replace(minute=13)
            worker.quotes['B09FMW755']=(D('1.01'),D('1.02'),D('1'),time.monotonic())
            await worker.manage_exits(now);await worker.manage_exits(now)
            self.assertEqual(worker.broker.submitted[-1],('SELL',3,D('1.00'),False))
            self.assertEqual(len(worker.broker.submitted),2)
            worker.broker.rows.append({'odno':'2','tot_ccld_qty':'3','avg_idx':'1','qty':'0'})
            worker.broker.holdings=[];await worker.reconcile('20261126')
            self.assertEqual(worker.ledger.summary()['realizedPnl'],372000)
            self.assertEqual(worker.ledger.summary()['openQuantity'],0)
            self.assertTrue(worker.lock.acquire())
            other=WorkerLock(runtime/'worker.lock');self.assertFalse(other.acquire())
            worker.lock.release();self.assertTrue(other.acquire());other.release();worker.ledger.close()

    async def test_stop_cancels_target_before_replacing_and_night_has_no_orders(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime=Path(directory);worker=PaperWorker(PaperSettings(runtime=runtime,autostart=False))
            now=datetime(2026,11,26,9,13,tzinfo=KST);worker.clock=lambda:now
            worker.ledger=Ledger(runtime/'db')
            worker.ledger.begin('B','20261126','B09FMW755','BUY',1,D('.6'),D('.5'),'ma120')
            worker.ledger.accepted('B','1');worker.ledger.cumulative_fill('1',1,'.6',2)
            lot=worker.ledger.active_lots()[0]
            worker.ledger.begin('T','20261126','B09FMW755','SELL',1,D('1.2'),D('.5'),'TARGET',lot['id'])
            worker.ledger.accepted('T','2')
            class Fake:
                cancelled=[];submitted=[]
                async def cancel(self,number):self.cancelled.append(number)
                async def order(self,*args,**kwargs):self.submitted.append((args,kwargs));return '3'
            worker.broker=Fake();worker.quotes['B09FMW755']=(D('.04'),D('.05'),D('.03'),time.monotonic())
            await worker.manage_exits(now);await worker.manage_exits(now)
            self.assertEqual(worker.broker.cancelled,['2']);self.assertEqual(worker.broker.submitted,[])
            worker.ledger.cumulative_fill('2',0,0,2,terminal=True)
            await worker.manage_exits(now)
            self.assertTrue(worker.broker.submitted[0][1]['market'])
            self.assertEqual(worker.ledger.pending()[0]['reason'],'STOP')
            worker.ledger.state(worker.ledger.pending()[0]['client_id'],'CANCELLED')
            await worker.manage_exits(now.replace(hour=8,minute=45))
            await worker.manage_exits(now.replace(hour=20,minute=0))
            self.assertEqual(len(worker.broker.submitted),1);worker.ledger.close()

    async def test_unknown_submission_is_not_resent_and_status_has_no_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime=Path(directory)
            worker=PaperWorker(PaperSettings(runtime=runtime,autostart=False))
            worker.clock=lambda:datetime(2026,11,26,9,12,tzinfo=KST)
            worker.ledger=Ledger(runtime/'ledger.db')
            class Fake:
                credentials=PaperCredentials('SECRETKEY','SECRETSECRET','12345678','user')
                calls=0
                async def order(self,*a,**kw):self.calls+=1;raise OrderUncertain('TRANSPORT')
            worker.broker=Fake()
            await worker.submit('one','B09FMW755','BUY',1,D('.4'),D('.6'),'below')
            await worker.submit('one','B09FMW755','BUY',1,D('.4'),D('.6'),'below')
            self.assertEqual(worker.broker.calls,1)
            self.assertTrue(worker.halted)
            data=json.dumps(worker.snapshot())
            for secret in ('SECRETKEY','SECRETSECRET','12345678'):self.assertNotIn(secret,data)
            worker.ledger.close()

    async def test_backend_startup_can_be_disabled_and_state_routes_work(self):
        from backend.app.main import app
        with patch.dict(os.environ,{'KIS_PAPER_AUTOSTART':'false'}):
            with TestClient(app) as client:
                response=client.get('/api/paper/status')
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['mode'],'paper')
                self.assertFalse(response.json()['autoStart'])
                with client.websocket_connect('/api/paper/stream') as stream:
                    self.assertEqual(stream.receive_json()['status'],'stopped')


if __name__=='__main__':unittest.main()
