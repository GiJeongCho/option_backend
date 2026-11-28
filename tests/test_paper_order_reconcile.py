"""2026-11-26 regressions: order-number formats, in-flight orders, expiry settlement,
cancel rejections, recovery-hold scope, silent WebSocket and repair logging."""
import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.paper_trading.broker import BrokerError
from backend.app.paper_trading.config import PaperCredentials, PaperSettings
from backend.app.paper_trading.diagnostics import entry_gates
from backend.app.paper_trading.ledger import Ledger, order_number
from backend.app.paper_trading.market import Instrument, KST
from backend.app.paper_trading.stream import PaperStream
from backend.app.paper_trading.trade_records import read_trades
from backend.app.paper_trading.worker import PaperWorker, expiry_value, strike_of

from backend.tests.test_paper_realtime import FakeSocket, until

DAY = '20261126'


def at(hour, minute, second=0, day=26):
    return datetime(2026, 11, day, hour, minute, second, tzinfo=KST)


def inquiry(odno, code, qty, price, filled, remaining, hour, average='0', original='         0'):
    """A row as the paper inquire-ccnl returned it on 2026-11-26 (space-padded numbers)."""
    return {'odno': odno, 'orgn_odno': original, 'pdno': code, 'sll_buy_dvsn_cd': '02', 'ord_qty': str(qty),
            'ord_idx': price, 'tot_ccld_qty': str(filled), 'qty': str(remaining), 'rjct_qty': '0',
            'ord_tmd': hour, 'avg_idx': average}


class Account:
    def __init__(self):
        self.rows = [];self.holdings = [];self.cancelled = [];self.index_calls = 0
        self.credentials = PaperCredentials('paper', 'secret', '12345678', 'user')
    async def orders(self, day):return self.rows, {}
    async def balance(self):return self.holdings, {'ord_psbl_cash': '5000000'}
    async def cancel(self, number):self.cancelled.append(number)
    async def index_close(self, day):self.index_calls += 1;return D('727.08')


def make_worker(directory, now):
    worker = PaperWorker(PaperSettings(runtime=Path(directory), autostart=False))
    worker.clock = lambda:now;worker.ledger = Ledger(Path(directory)/'ledger.db')
    worker.broker = Account();return worker


class OrderNumberTest(unittest.IsolatedAsyncioTestCase):
    def test_reply_and_inquiry_formats_are_the_same_order(self):
        self.assertEqual(order_number('0000001256'), order_number('      1256'))
        self.assertEqual(order_number('         0'), '')
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory)/'db')
            ledger.begin('A', DAY, 'B09FMW760', 'BUY', 1, D('.4'), D('.5'), 'below_p0');ledger.accepted('A', '0000001256')
            ledger.begin('B', DAY, 'B09FMW752', 'BUY', 1, D('.4'), D('.5'), 'below_p0')
            with self.assertRaises(ValueError):ledger.accepted('B', '      1256')
            self.assertTrue(ledger.cumulative_fill('      1256', 1, '.4', 2, day=DAY))
            ledger.close()

    async def test_11_26_orders_reconcile_fill_and_cancellations(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(9, 17, 30))
            for client, code, qty, price, number in (('F', 'B09FMW760', 8, '.38', '0000001256'),
                                                     ('C', 'B09FMW752', 2, '.88', '0000001263')):
                worker.ledger.begin(client, DAY, code, 'BUY', qty, D(price), D('.48'), 'below_p0')
                worker.ledger.accepted(client, number)
            worker.ledger.state('C', 'CANCEL_PENDING')
            worker.broker.rows = [inquiry('      1256', 'B09FMW760', 8, '0.38', 8, 0, '091651', '0.35875000'),
                                  inquiry('      1263', 'B09FMW752', 2, '0.88', 0, 0, '091654'),
                                  inquiry('      1306', 'B09FMW752', 2, '0.00', 0, 2, '091724', original='      1263')]
            worker.broker.holdings = [{'shtn_pdno': 'B09FMW760', 'cblc_qty': '8', 'sll_buy_dvsn_name': '매수'}]
            await worker.reconcile(DAY)
            self.assertFalse(worker.halted);self.assertEqual(worker.halt_detail, '')
            status = {r['client_id']:r['status'] for r in worker.ledger.db.execute('SELECT client_id,status FROM orders')}
            self.assertEqual(status, {'F': 'FILLED', 'C': 'CANCELLED'})
            lot = worker.ledger.active_lots()[0]
            self.assertEqual((lot['code'], lot['remaining'], D(lot['buy']), D(lot['target'])), ('B09FMW760', 8, D('.35875'), D('.72')))
            worker.ledger.close()

    async def test_unmatched_order_states_why_entries_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(9, 17));worker.authenticated = True;worker.status = 'running'
            worker.settings = PaperSettings(runtime=Path(directory), autostart=True)
            worker.ledger.begin('F', DAY, 'B09FMW760', 'BUY', 8, D('.38'), D('.48'), 'below_p0')
            worker.ledger.accepted('F', '0000001256')
            await worker.reconcile(DAY)
            self.assertTrue(worker.halted)
            self.assertIn('접수 주문이 증권사 조회에서 확인되지 않음', worker.halt_detail)
            check = next(item for item in entry_gates(worker, worker.clock()) if item['reason'] == 'ACCOUNT_CHECK')
            self.assertIn('사유: 접수 주문이', check['detail'])
            worker.ledger.close()

    async def test_order_on_the_wire_is_neither_unresolved_nor_recovered(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(9, 16, 51));release = asyncio.Event()
            async def order(*args, **kwargs):await release.wait();return '0000001256'
            worker.broker.order = order
            task = asyncio.create_task(worker.submit('S', 'B09FMW760', 'BUY', 8, D('.38'), D('.48'), 'below_p0'))
            await until(lambda:worker.inflight)
            # KIS already lists the order while its reply is still on the way.
            worker.broker.rows = [inquiry('      1256', 'B09FMW760', 8, '0.38', 0, 8, '091651')]
            await worker.reconcile(DAY)
            self.assertFalse(worker.halted)
            self.assertIsNone(worker.ledger.pending()[0]['broker_id'])
            self.assertFalse(any(e['code'] == 'ORDER_RECOVERED' for e in worker.events))
            release.set();await task
            self.assertEqual(worker.ledger.pending()[0]['broker_id'], '0000001256')
            self.assertEqual(worker.inflight, set())
            await worker.reconcile(DAY);self.assertFalse(worker.halted)
            worker.ledger.close()


class ExpirySettlementTest(unittest.IsolatedAsyncioTestCase):
    def test_intrinsic_value_from_strike_and_kospi200_close(self):
        self.assertEqual(strike_of('위클리C 2611W4   760.0'), D('760.0'))
        self.assertIsNone(strike_of('위클리C'))
        self.assertEqual(expiry_value('CALL', D('760.0'), D('727.08')), D('0.00'))
        self.assertEqual(expiry_value('PUT', D('760.0'), D('727.08')), D('32.92'))
        self.assertEqual(expiry_value('CALL', D('700.0'), D('727.08')), D('27.08'))

    async def test_expired_lot_settles_only_after_the_broker_releases_it(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(0, 5, day=27))
            worker.ledger.save_instruments([Instrument('B09FMW760', 'KR4B09FM7601', 'CALL', '09FMW', DAY, '위클리C 2611W4   760.0')])
            worker.ledger.begin('F', DAY, 'B09FMW760', 'BUY', 8, D('.38'), D('.48'), 'below_p0')
            worker.ledger.accepted('F', '0000001256');worker.ledger.cumulative_fill('0000001256', 8, '0.35875', 2, day=DAY)
            worker.broker.holdings = [{'shtn_pdno': 'B09FMW760', 'cblc_qty': '8', 'sll_buy_dvsn_name': '매수'}]
            await worker.reconcile('20261127')
            self.assertTrue(worker.halted);self.assertIn('증권사 잔고에 아직 8계약', worker.halt_detail)
            self.assertEqual(worker.broker.index_calls, 0)
            worker.broker.holdings = []
            await worker.reconcile('20261127')
            self.assertFalse(worker.halted);self.assertEqual(worker.ledger.active_lots(), [])
            self.assertEqual(worker.ledger.summary()['realizedPnl'], -721500)
            fill = dict(worker.ledger.db.execute("SELECT * FROM fills WHERE source='expiry_settlement'").fetchone())
            self.assertEqual((fill['day'], fill['side'], fill['quantity'], D(fill['price']), D(fill['fee'])), (DAY, 'SELL', 8, D(0), D(0)))
            trades = read_trades(worker, DAY)
            settled = next(r for r in trades['records'] if r['source'] == 'expiry_settlement')
            self.assertEqual(settled['reason'], '만기 결제(KOSPI200 종가 기준)');self.assertEqual(settled['realizedPnl'], -721500)
            self.assertTrue(any(e['code'] == 'EXPIRY_SETTLED' for e in worker.events))
            await worker.reconcile('20261127');self.assertEqual(worker.broker.index_calls, 1)
            worker.ledger.close()


class CancelTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_cancel_is_logged_and_retried_with_backoff(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(9, 17));calls = []
            async def cancel(number):calls.append(number);raise BrokerError('40580000', 200)
            worker.broker.cancel = cancel
            worker.ledger.begin('F', DAY, 'B09FMW760', 'BUY', 8, D('.38'), D('.48'), 'below_p0')
            worker.ledger.accepted('F', '0000001256')
            start = at(9, 17)
            for offset, expected in ((0, 1), (3, 1), (6, 2), (14, 2), (17, 3)):
                await worker.cancel_order(worker.ledger.pending()[0], start+timedelta(seconds=offset), 'ORDER_TTL')
                self.assertEqual(len(calls), expected, offset)
            self.assertEqual(worker.ledger.pending()[0]['status'], 'ACCEPTED')
            self.assertTrue(any(e['code'] == 'CANCEL_REJECTED' and '40580000' in e['message'] for e in worker.events))
            worker.ledger.close()

    async def test_repair_of_an_unrelated_code_keeps_working_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(9, 17))
            worker.ledger.begin('F', DAY, 'B09FMW760', 'BUY', 8, D('.38'), D('.48'), 'below_p0')
            worker.ledger.accepted('F', '0000001256')
            worker.stream_state = 'connected';worker.recovery_needed = False
            worker.signals = SimpleNamespace(plans={'B09FMW760': {'pair': 'C09FMW710'}})
            worker.quotes['B09FMW760'] = (D('.38'), D('.39'), D('.37'), time.monotonic())
            worker.repair_codes = {'C09FMW697': time.monotonic()}
            await worker.cancel_pending_entries(at(9, 17))
            self.assertEqual(worker.broker.cancelled, [])
            worker.repair_codes['C09FMW710'] = time.monotonic()
            await worker.cancel_pending_entries(at(9, 17))
            self.assertEqual(worker.broker.cancelled, ['0000001256'])
            self.assertEqual(worker.ledger.meta('cancel:F')['cause'], 'RECOVERY_HOLD')
            worker.ledger.close()


class RepairLogTest(unittest.IsolatedAsyncioTestCase):
    async def test_repair_event_names_codes_and_reasons(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = make_worker(directory, at(9, 17))
            class Recovery:
                async def ensure(self, *args):return True
            worker.recovery = Recovery()
            worker.flag_repair(['B09FMW760'], '09:16 불완전 분봉')
            self.assertTrue(await worker.repair(DAY, dict(worker.repair_codes)))
            self.assertEqual(worker.repair_codes, {})
            self.assertIn('B09FMW760(09:16 불완전 분봉)', next(e['message'] for e in worker.events if e['code'] == 'MINUTE_REPAIR'))
            worker.ledger.close()


class StreamIdleTest(unittest.IsolatedAsyncioTestCase):
    def make(self, states, clock):
        broker = SimpleNamespace(credentials=PaperCredentials('p', 's', '12345678', 'user'), invalidated=[])
        async def approval():return 'approval'
        broker.approval = approval;broker.invalidate_approval = lambda:broker.invalidated.append(1)
        async def ignore(*args):pass
        stream = PaperStream(broker, ignore, ignore, states.append, idle_seconds=.3);stream.clock = clock
        return stream, broker

    async def test_silent_connection_reconnects_during_market_hours(self):
        sockets = [];states = [];stop = asyncio.Event()
        stream, broker = self.make(states, lambda:at(10, 30))
        def connect(*args, **kwargs):sockets.append(FakeSocket());return sockets[-1]
        with patch('backend.app.paper_trading.stream.websockets.connect', side_effect=connect):
            task = asyncio.create_task(stream.run(['B09FMW760'], stop))
            await until(lambda:sockets and len(sockets[0].sent) == 2)
            sockets[0].ack('H0IFCNI9', 'user');sockets[0].ack('H0IOCNT0', 'B09FMW760')
            sockets[0].tick('B09FMW760', 5)
            await until(lambda:'error:NO_DATA' in states)
            await until(lambda:len(sockets) == 2, timeout=6)
            stop.set();await task
        self.assertEqual(broker.invalidated, [])
        self.assertIn('disconnected', states)

    async def test_no_trade_today_or_after_hours_never_trips(self):
        for clock, tick in ((lambda:at(10, 30), False), (lambda:at(16, 0), True)):
            sockets = [];states = [];stop = asyncio.Event()
            stream, _ = self.make(states, clock)
            def connect(*args, **kwargs):sockets.append(FakeSocket());return sockets[-1]
            with patch('backend.app.paper_trading.stream.websockets.connect', side_effect=connect):
                task = asyncio.create_task(stream.run(['B09FMW760'], stop))
                await until(lambda:sockets and len(sockets[0].sent) == 2)
                sockets[0].ack('H0IFCNI9', 'user');sockets[0].ack('H0IOCNT0', 'B09FMW760')
                if tick:sockets[0].tick('B09FMW760', 5)
                await asyncio.sleep(1)
                stop.set();await task
            self.assertNotIn('error:NO_DATA', states);self.assertEqual(len(sockets), 1)


if __name__ == '__main__':unittest.main()
