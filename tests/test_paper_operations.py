"""Reconcile stalled history and report confirmed trades without inventing executions."""
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app.paper_trading.broker import BrokerError,PaperBroker
from backend.app.paper_trading.config import PaperCredentials,PaperSettings
from backend.app.paper_trading.ledger import Ledger
from backend.app.paper_trading.market import KST
from backend.app.paper_trading.recovery import DataRecovery
from backend.app.paper_trading.worker import PaperWorker
from backend.tests.test_paper_recovery import minute_row

DAY='20261123'
CODE='B09FMW877'


class DailyRecoveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.ledger=Ledger(Path(self.temp.name)/'db');self.addCleanup(self.ledger.close)
        self.now=datetime(2026,11,24,15,7,tzinfo=KST)

    def broker(self,volume=3,regular=True,preopen=False):
        class Broker:
            calls=[]
            async def minute_bars(inner,code,day,hour,past):
                inner.calls.append(hour)
                if hour=='085959':return [minute_row(845,'.4',DAY,1)] if preopen else []
                if hour=='152100':
                    return [minute_row(1520,'.6',DAY,1),minute_row(1325,'.5',DAY,2)] if regular else [minute_row(1520,'.6',DAY,1)]
                # KIS can repeat the earliest trade even for a cursor earlier than it.
                return [minute_row(1325,'.5',DAY,2)] if regular else [minute_row(1520,'.6',DAY,1)]
            async def daily_bar(inner,code,day):
                return {'acml_vol':str(volume),'futs_oprc':'.4' if preopen else '.5' if regular else '.6',
                        'futs_hgpr':'.6','futs_lwpr':'.4' if preopen else '.5' if regular else '.6','futs_prpr':'.6'}
        return Broker()

    async def test_stalled_earliest_page_completes_only_after_daily_reconciliation(self):
        broker=self.broker();recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        self.assertTrue(await recovery.previous_minutes(CODE,DAY))
        coverage=self.ledger.coverage(CODE,DAY)
        self.assertEqual(coverage['lastResult'],'DAILY_RECONCILED')
        self.assertEqual((coverage['fetchedVolume'],coverage['dailyVolume']),(3,3))
        self.assertEqual(list(self.ledger.candles(CODE,DAY)),[1325])
        count=len(broker.calls)
        self.assertTrue(await recovery.previous_minutes(CODE,DAY));self.assertEqual(len(broker.calls),count)

    async def test_mismatch_stays_incomplete_and_backoff_prevents_repeat_requests(self):
        broker=self.broker(volume=4);recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        self.assertFalse(await recovery.previous_minutes(CODE,DAY))
        self.assertEqual(recovery.detail(CODE,DAY)['result'],'DAILY_MISMATCH')
        calls=len(broker.calls)
        self.assertFalse(await recovery.previous_minutes(CODE,DAY));self.assertEqual(len(broker.calls),calls)
        self.now+=timedelta(seconds=301)
        self.assertFalse(await recovery.previous_minutes(CODE,DAY));self.assertGreater(len(broker.calls),calls)

    async def test_preopen_and_auction_are_audit_only_even_when_daily_matches(self):
        broker=self.broker(volume=4,preopen=True);recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        self.assertTrue(await recovery.previous_minutes(CODE,DAY))
        self.assertIn('845',self.ledger.coverage(CODE,DAY)['validation'])
        self.assertIn('1520',self.ledger.coverage(CODE,DAY)['validation'])
        self.assertEqual(list(self.ledger.candles(CODE,DAY)),[1325])

    async def test_only_auction_trades_do_not_create_previous_day_strategy_bars(self):
        broker=self.broker(volume=1,regular=False);recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        self.assertFalse(await recovery.previous_minutes(CODE,DAY))
        self.assertEqual(recovery.detail(CODE,DAY)['result'],'NO_SESSION_TRADES')
        self.assertTrue(self.ledger.coverage(CODE,DAY)['complete']);self.assertEqual(self.ledger.candles(CODE,DAY),{})
        calls=len(broker.calls);self.now+=timedelta(seconds=120)
        self.assertFalse(await recovery.previous_minutes(CODE,DAY));self.assertEqual(len(broker.calls),calls)

    async def test_legacy_stalled_checkpoint_refetches_top_boundary_once(self):
        self.ledger.save_coverage(CODE,DAY,{'through':1519,'cursor':'132459','complete':False,
                                          'checkedAt':self.now.isoformat()})
        broker=self.broker();recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        self.assertTrue(await recovery.previous_minutes(CODE,DAY))
        self.assertEqual(broker.calls[0],'152100')

    async def test_rate_limit_is_not_misreported_as_empty_history(self):
        class Broker:
            calls=0
            async def minute_bars(inner,*args):inner.calls+=1;raise BrokerError('EGW00201',200)
        broker=Broker();recovery=DataRecovery(broker,self.ledger,lambda:self.now)
        with self.assertRaises(BrokerError):await recovery.previous_minutes(CODE,DAY)
        self.assertEqual(recovery.detail(CODE,DAY)['result'],'RATE_LIMIT')
        self.assertFalse(await recovery.previous_minutes(CODE,DAY));self.assertEqual(broker.calls,1)


class TradeRecordsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.runtime=Path(self.temp.name);self.path=self.runtime/'ledger.sqlite3'
        self.ledger=Ledger(self.path);self.addCleanup(lambda:self.ledger.close())
        self.worker=PaperWorker(PaperSettings(runtime=self.runtime,autostart=False));self.worker.ledger=self.ledger
        self.worker.clock=lambda:datetime(2026,11,23,10,tzinfo=KST)

    def order(self,client='B',side='BUY',qty=3,price='.5',reason='below_p0',lot=None,day=DAY):
        self.ledger.begin(client,day,CODE,side,qty,D(price),D('.6'),reason,lot_id=lot)
        self.ledger.accepted(client,client)

    def fill(self,client,qty,price,minute=12):
        return self.ledger.cumulative_fill(client,qty,price,2,day=DAY,
             confirmed_at=datetime(2026,11,23,9,minute,tzinfo=KST).isoformat())

    def test_only_confirmed_deltas_appear_with_cash_and_realized_pnl(self):
        self.order();self.order('unfilled');self.order('rejected');self.ledger.state('rejected','REJECTED')
        self.assertEqual(self.worker.trade_report(DAY)['records'],[])
        self.fill('B',1,'.5');self.fill('B',3,'.6',13);self.fill('B',3,'.6',13)
        lots=self.ledger.active_lots()
        self.order('S','SELL',1,'1','TARGET',lots[0]['id']);self.fill('S',1,'1',20)
        report=self.worker.trade_report(DAY)
        self.assertEqual(len(report['records']),3)
        self.assertEqual((report['summary']['buyQuantity'],report['summary']['sellQuantity']),(3,1))
        self.assertEqual(report['summary']['buyAmount'],450000)
        self.assertEqual(report['summary']['realizedPnl'],124000)
        self.assertEqual(sum(r['cashflow'] for r in report['records']),-202000)
        self.assertEqual(sum(r['fee'] for r in report['records']),2000)
        self.assertEqual([r['price'] for r in report['records'] if r['side']=='BUY'],[.65,.5])
        self.assertTrue(all(r['confirmedAt'] for r in report['records']))

    def test_fill_journal_failure_rolls_back_orders_and_lots(self):
        self.order()
        self.ledger.db.executescript("CREATE TRIGGER fail_journal BEFORE INSERT ON fills BEGIN SELECT RAISE(ABORT,'test failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):self.fill('B',1,'.5')
        self.assertEqual(self.ledger.active_lots(),[])
        self.assertEqual(self.worker.trade_report(DAY)['records'],[])
        self.assertEqual(self.ledger.summary()['filledQuantity'],0)

    def test_legacy_migration_preserves_quantity_and_does_not_invent_old_time(self):
        self.order();self.fill('B',1,'.5')
        self.ledger.db.execute('DROP TABLE fills');self.ledger.db.commit();self.ledger.close()
        self.ledger=Ledger(self.path);self.worker.ledger=self.ledger
        report=self.worker.trade_report(DAY)
        self.assertIsNone(report['records'][0]['confirmedAt'])
        self.assertEqual(report['records'][0]['source'],'legacy_cumulative')
        self.fill('B',3,'.6')
        self.assertEqual(self.worker.trade_report(DAY)['summary']['buyQuantity'],3)
        self.ledger.close();self.ledger=Ledger(self.path);self.worker.ledger=self.ledger
        self.assertEqual(len(self.worker.trade_report(DAY)['records']),2)

    def test_legacy_read_only_query_does_not_create_a_fill_table(self):
        self.order();self.fill('B',1,'.5')
        self.ledger.db.execute('DROP TABLE fills');self.ledger.db.commit()
        self.worker.ledger=None
        report=self.worker.trade_report(DAY)
        self.assertEqual(report['summary']['buyQuantity'],1)
        self.assertIsNone(report['records'][0]['confirmedAt'])
        self.assertEqual(self.ledger.db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='fills'").fetchone()[0],0)

    def test_date_route_is_read_only_and_rejects_invalid_calendar_dates(self):
        from backend.app.main import app
        self.order();self.fill('B',1,'.5')
        # TestClient runs its event loop in another thread; use the stopped-worker read-only path.
        self.worker.ledger=None
        with patch.object(app.state,'paper_worker',self.worker,create=True):
            client=TestClient(app)
            self.assertEqual(client.get('/api/paper/trades?date='+DAY).json()['summary']['buyQuantity'],1)
            self.assertEqual(client.get('/api/paper/trades?date=20261124').json()['records'],[])
            self.assertEqual(client.get('/api/paper/trades?date=20260230').status_code,400)
            self.assertEqual(client.get('/api/paper/trades?date=invalid').status_code,422)
        self.assertEqual(self.ledger.summary()['orders'],1)


class RequestTelemetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_counts_actual_get_attempts_and_detects_limit_without_exposing_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            seen=[];notices=[]
            def handler(request):
                seen.append(request.method);broker.last_call=-100
                return httpx.Response(200,json={'rt_cd':'1','msg_cd':'EGW00201'} if len(seen)==1 else {'rt_cd':'0','output1':{}})
            broker=PaperBroker(PaperCredentials('private-key','private-secret','12345678','private-id'),Path(directory),httpx.MockTransport(handler))
            broker.token='private-token';broker.expires_at=time.time()+3600
            broker.on_rate_limit=lambda code,status:notices.append((code,status))
            try:
                await broker.quote(CODE)
                stats=broker.request_stats()
                self.assertEqual((stats['totalRequests'],stats['requestsLast60s'],stats['rateLimitResponses']),(2,2,1))
                self.assertEqual(notices,[('EGW00201',200)])
                self.assertEqual(seen,['GET','GET'])
                for secret in ('private-key','private-secret','private-token','12345678','private-id'):self.assertNotIn(secret,json.dumps(stats))
            finally:await broker.close()


if __name__=='__main__':unittest.main()
