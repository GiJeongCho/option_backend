"""Live minute verification, in-place WebSocket subscriptions and REST budgeting."""
import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from backend.app.paper_trading.broker import PaperBroker, RateGate, PRIORITY_DATA, PRIORITY_ORDER
from backend.app.paper_trading.config import PaperCredentials, PaperSettings
from backend.app.paper_trading.ledger import Ledger
from backend.app.paper_trading.market import Candle, Instrument, KST, TickBars
from backend.app.paper_trading.strategy import MainSignals
from backend.app.paper_trading.stream import PaperStream, failure_detail
from backend.app.paper_trading.worker import PaperWorker

DAY = '20261126'
CODE = 'B09FMW755'
OTHER = 'C09FMW755'
ITEMS = [Instrument(CODE, 'KR4B09FM7551', 'CALL', 'g', DAY, 'c'), Instrument(OTHER, 'KR4C09FM7551', 'PUT', 'g', DAY, 'p')]


def at(hour, minute, second=0):
    return datetime(2026, 11, 26, hour, minute, second, tzinfo=KST)


def bar(minute, price='.6', day=DAY, volume=10):
    p = D(price);return Candle(day, minute, p, p, p, p, volume)


async def until(condition, timeout=3):
    deadline = time.monotonic()+timeout
    while not condition():
        if time.monotonic() > deadline:raise AssertionError('condition not reached')
        await asyncio.sleep(.01)


class RateGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_orders_jump_queued_history_requests_and_cancelled_waiters_do_not_block(self):
        gate = RateGate();served = []
        await gate.acquire(PRIORITY_DATA)

        async def request(priority, name):
            await gate.acquire(priority);served.append(name);gate.release()
        tasks = [asyncio.create_task(request(PRIORITY_DATA, 'minute-1')), asyncio.create_task(request(PRIORITY_DATA, 'minute-2'))]
        abandoned = asyncio.create_task(request(PRIORITY_DATA, 'abandoned'))
        tasks.append(asyncio.create_task(request(PRIORITY_ORDER, 'order')))
        await asyncio.sleep(0);abandoned.cancel()
        gate.release()
        await asyncio.gather(*tasks)
        self.assertEqual(served, ['order', 'minute-1', 'minute-2'])
        self.assertFalse(gate.busy);self.assertEqual(gate.waiting(), 0)

    async def test_approval_key_is_reused_until_invalidated(self):
        paths = []
        with tempfile.TemporaryDirectory() as directory:
            def handler(request):
                paths.append(request.url.path);broker.last_call = -100
                return httpx.Response(200, json={'approval_key': f'approval-{len(paths)}'})
            broker = PaperBroker(PaperCredentials('paper', 'secret', '12345678', 'user'), Path(directory), httpx.MockTransport(handler))
            try:
                self.assertEqual(await broker.approval(), 'approval-1')
                self.assertEqual(await broker.approval(), 'approval-1')
                broker.invalidate_approval()
                self.assertEqual(await broker.approval(), 'approval-2')
                self.assertEqual(paths, ['/oauth2/Approval']*2)
                self.assertEqual(broker.request_stats()['approvalRequests'], 2)
                self.assertNotIn('approval-2', json.dumps(broker.request_stats()))
            finally:await broker.close()


class FakeSocket:
    def __init__(self):self.sent = [];self.frames = asyncio.Queue()
    async def send(self, value):self.sent.append(json.loads(value))
    async def recv(self):return await self.frames.get()
    async def pong(self, data):pass
    async def __aenter__(self):return self
    async def __aexit__(self, *args):pass
    def ack(self, tr, key, message='SUBSCRIBE SUCCESS'):
        self.frames.put_nowait(json.dumps({'header': {'tr_id': tr, 'tr_key': key}, 'body': {'rt_cd': '0', 'msg1': message}}))
    def tick(self, code, cumulative):
        row = ['0']*58;row[0] = code;row[1] = '100000';row[2] = '.5';row[9] = '1';row[10] = str(cumulative);row[41] = '.51';row[42] = '.49'
        self.frames.put_nowait('0|H0IOCNT0|1|'+'^'.join(row))
    def actions(self):return [(m['header']['tr_type'], m['body']['input']['tr_key']) for m in self.sent]


class StreamSubscriptionTest(unittest.IsolatedAsyncioTestCase):
    async def test_subscription_change_uses_the_live_connection(self):
        socket = FakeSocket();states = [];ticks = [];stop = asyncio.Event();connects = []
        broker = SimpleNamespace(credentials=PaperCredentials('p', 's', '12345678', 'user'))
        async def approval():return 'approval'
        broker.approval = approval
        async def on_tick(*args):ticks.append(args[0])
        async def on_notice(*args):pass
        stream = PaperStream(broker, on_tick, on_notice, states.append)
        def connect(*args, **kwargs):connects.append(1);return socket
        with patch('backend.app.paper_trading.stream.websockets.connect', side_effect=connect):
            task = asyncio.create_task(stream.run([CODE, 'B09FMW760'], stop))
            await until(lambda:len(socket.sent) == 3)
            for tr, key in (('H0IFCNI9', 'user'), ('H0IOCNT0', CODE), ('H0IOCNT0', 'B09FMW760')):socket.ack(tr, key)
            await until(lambda:'connected' in states)
            stream.update([CODE, OTHER])
            await until(lambda:len(socket.sent) == 5)
            self.assertEqual(socket.actions()[3:], [('2', 'B09FMW760'), ('1', OTHER)])
            socket.ack('H0IOCNT0', 'B09FMW760', 'UNSUBSCRIBE SUCCESS');socket.ack('H0IOCNT0', OTHER)
            socket.tick('B09FMW760', 5);socket.tick(OTHER, 7)
            await until(lambda:ticks)
            stop.set();await task
        self.assertEqual(len(connects), 1);self.assertEqual(stream.connections, 1)
        self.assertNotIn('disconnected', states)
        self.assertEqual(ticks, [OTHER])
        with self.assertRaises(ValueError):stream.update([f'B09FMW{n:03d}' for n in range(40)])

    async def test_rejected_handshake_discards_approval_but_server_close_reuses_it(self):
        class InvalidMessage(Exception):pass
        class ConnectionClosedError(Exception):pass
        calls = {'invalidate': 0}
        broker = SimpleNamespace(credentials=PaperCredentials('p', 's', '12345678', 'user'))
        async def approval():return 'approval'
        broker.approval = approval
        broker.invalidate_approval = lambda:calls.__setitem__('invalidate', calls['invalidate']+1)
        async def ignore(*args):pass
        for error, expected in ((InvalidMessage, 1), (ConnectionClosedError, 1)):
            stop = asyncio.Event();states = []
            def on_state(value):
                states.append(value)
                if value == 'disconnected':stop.set()
            with patch('backend.app.paper_trading.stream.websockets.connect', side_effect=error()):
                await PaperStream(broker, ignore, ignore, on_state).run([CODE], stop)
            self.assertEqual(calls['invalidate'], expected)
            self.assertIn('error:'+error.__name__, states)
        response = SimpleNamespace(status_code=403)
        self.assertEqual(failure_detail(type('InvalidStatus', (Exception,), {})()), 'InvalidStatus')
        rejected = type('InvalidStatus', (Exception,), {})();rejected.response = response
        self.assertEqual(failure_detail(rejected), 'InvalidStatus:403')


class TickContinuityTest(unittest.TestCase):
    def test_late_tick_for_a_closed_minute_requests_repair_instead_of_a_new_candle(self):
        bars = TickBars()
        bars.push(CODE, at(10, 0, 10), D('.5'), 1, 1)
        self.assertEqual(bars.flush(at(10, 1, 1)), [])
        closed = bars.flush(at(10, 1, 3))
        self.assertEqual([c.minute for _, c in closed], [1000])
        self.assertIsNone(bars.push(CODE, at(10, 0, 59), D('.7'), 1, 2))
        self.assertNotIn(CODE, bars.current);self.assertEqual(bars.take_repairs(), {CODE})

    def test_outage_holds_candles_until_continuity_is_proven(self):
        bars = TickBars()
        bars.push(CODE, at(10, 0, 5), D('.5'), 1, 1);bars.push(CODE, at(10, 1, 5), D('.5'), 1, 2)
        bars.push(OTHER, at(10, 0, 5), D('.5'), 2, 2);bars.push(OTHER, at(10, 1, 5), D('.5'), 2, 4)
        bars.mark_outage()
        self.assertEqual(bars.suspect, {CODE, OTHER})
        self.assertEqual(bars.flush(at(10, 2, 30)), [])
        completed = bars.push(CODE, at(10, 2, 31), D('.6'), 1, 3)
        self.assertTrue(completed.valid());self.assertEqual(completed.minute, 1001)
        broken = bars.push(OTHER, at(10, 2, 31), D('.6'), 1, 9)
        self.assertFalse(broken.valid())
        self.assertEqual(bars.suspect, set());self.assertEqual(bars.take_repairs(), {OTHER})

    def test_resolve_and_pre_open_ticks(self):
        bars = TickBars()
        self.assertIsNone(bars.push(CODE, at(8, 59, 50), D('.5'), 3, 3))
        first = bars.push(CODE, at(9, 0, 1), D('.5'), 1, 4)
        self.assertIsNone(first);self.assertFalse(bars.repair)
        bars.mark_outage();bars.resolve(CODE)
        self.assertFalse(bars.current[CODE].complete);self.assertNotIn(CODE, bars.last_time)
        bars.drop(CODE);self.assertNotIn(CODE, bars.current)


class WorkerHarness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name)
        self.ledger = Ledger(self.runtime/'db');self.addCleanup(self.ledger.close)
        self.now = at(10, 5)
        self.worker = PaperWorker(PaperSettings(runtime=self.runtime, autostart=False))
        self.worker.clock = lambda:self.now;self.worker.ledger = self.ledger
        self.worker.universe = ITEMS;self.worker.prior_date = '20261125'
        signals = MainSignals(ITEMS, DAY);signals.p0 = {CODE: D('.6'), OTHER: D('.6')};signals.blocked = ''
        self.worker.signals = signals
        self.worker.full_ready = True;self.worker.data_ready = True;self.worker.recovery_needed = False
        self.worker.stream_state = 'connected';self.worker.subscribed = [CODE, OTHER]


class ReconnectTest(WorkerHarness):
    async def test_reconnect_verifies_by_cumulative_volume_and_repairs_only_broken_codes(self):
        w = self.worker;self.now = at(10, 0, 30)
        await w.on_tick(CODE, at(10, 0, 30), D('.5'), 1, 10, D('.51'), D('.49'))
        await w.on_tick(OTHER, at(10, 0, 30), D('.5'), 2, 20, D('.51'), D('.49'))
        w.on_stream('disconnected')
        self.assertFalse(w.data_ready);self.assertTrue(w.recovering);self.assertEqual(w.quotes, {})
        w.on_stream('connected')
        self.now = at(10, 0, 33)
        await w.on_tick(CODE, at(10, 0, 33), D('.5'), 1, 11, D('.51'), D('.49'))
        await w.on_tick(OTHER, at(10, 0, 33), D('.5'), 1, 25, D('.51'), D('.49'))
        self.assertEqual(set(w.repair_codes), {OTHER});self.assertEqual(w.bars.suspect, set())
        ensured = []
        class Recovery:
            async def ensure(self, code, day, now):ensured.append(code);return True
        w.recovery = Recovery()
        self.assertTrue(await w.warmup(DAY, dict(w.repair_codes)))
        self.assertEqual(ensured, [OTHER]);self.assertEqual(w.repair_codes, {});self.assertFalse(w.recovering)

    async def test_quiet_codes_are_resolved_from_rest_shortly_after_reconnecting(self):
        w = self.worker;self.now = at(10, 0, 30)
        await w.on_tick(CODE, at(10, 0, 30), D('.5'), 1, 10, D('.51'), D('.49'))
        w.on_stream('disconnected');w.on_stream('connected')
        w.expire_suspects();self.assertEqual(w.repair_codes, {})
        w.reconnected_at -= 5;w.expire_suspects()
        self.assertEqual(set(w.repair_codes), {CODE});self.assertEqual(w.bars.suspect, set())

    async def test_unrelated_codes_and_rest_covered_partials_do_not_trigger_repairs(self):
        w = self.worker
        self.ledger.save_coverage(CODE, DAY, {'through': 1001, 'complete': True})
        w.accept_candle(CODE, Candle(DAY, 1001, D('.5'), D('.5'), D('.5'), D('.5'), 1, False))
        self.assertEqual(w.repair_codes, {})
        w.flag_repair(['B09FMW999']);self.assertEqual(w.repair_codes, {})
        w.accept_candle(CODE, Candle(DAY, 1002, D('.5'), D('.5'), D('.5'), D('.5'), 1, False))
        self.assertEqual(set(w.repair_codes), {CODE})


class WarmupFlagTest(WorkerHarness):
    async def test_flags_raised_before_p0_is_frozen_are_kept_then_filtered_and_block_entries(self):
        w = self.worker;w.full_ready = False;w.signals.p0 = {}
        w.flag_repair([CODE, 'B09FMW999'])
        self.assertEqual(set(w.repair_codes), {CODE, 'B09FMW999'})
        for code in (CODE, OTHER):
            self.ledger.save_candle(code, bar(900));self.ledger.save_candle(code, bar(900, day='20261125'))
        class Broker:
            credentials = PaperCredentials('p', 's', '12345678', 'user')
            async def orders(self, day):return [], {}
            async def balance(self):return [], {'ord_psbl_cash': '5000000'}
        class Stream:
            def __init__(self, *args):self.connections = 0
            def update(self, codes):pass
            async def run(self, codes, stop):await stop.wait()
        w.broker = Broker();w.subscribed = []
        with patch('backend.app.paper_trading.worker.PaperStream', Stream):
            await w.after_ready(DAY)
            try:
                self.assertTrue(w.full_ready);self.assertEqual(set(w.signals.p0), {CODE, OTHER})
                self.assertEqual(set(w.repair_codes), {CODE})
                self.assertFalse(w.data_ready);self.assertTrue(w.recovering)
            finally:await w.stop_tasks()


class AuditTest(WorkerHarness):
    def prepare(self, rest_volume):
        for minute in (1000, 1001):
            self.ledger.save_candle(CODE, bar(minute));self.worker.signals.add(CODE, bar(minute))
        self.ledger.save_coverage(CODE, DAY, {'through': 959, 'complete': True})
        ledger = self.ledger;calls = []
        class Recovery:
            async def ensure(self, code, day, asof):
                calls.append((code, asof))
                ledger.save_candle(code, bar(1000));ledger.save_candle(code, bar(1001, volume=rest_volume))
                ledger.save_coverage(code, day, {'through': 1003, 'complete': True})
                return True
        self.worker.recovery = Recovery()
        return calls

    async def test_mismatch_is_replaced_by_rest_and_schedules_a_signal_rebuild(self):
        calls = self.prepare(rest_volume=12)
        self.assertEqual(self.worker.next_audit_code(self.now), CODE)
        await self.worker.audit_code(CODE, DAY)
        self.assertEqual(calls, [(CODE, at(10, 4))])
        self.assertTrue(self.worker.rebuild_due);self.assertTrue(self.worker.data_ready)
        self.assertEqual(self.worker.audit['mismatches'], 1);self.assertEqual(self.worker.audit['lastMismatch']['minutes'], [1001])
        self.assertEqual(self.ledger.candles(CODE, DAY)[1001].volume, 12)
        self.assertIn('AUDIT_MISMATCH', [e['code'] for e in self.worker.events])
        self.assertIsNone(self.worker.next_audit_code(self.now))

    async def test_matching_rest_leaves_signals_untouched(self):
        self.prepare(rest_volume=10)
        await self.worker.audit_code(CODE, DAY)
        self.assertFalse(self.worker.rebuild_due);self.assertEqual(self.worker.audit['checked'], 1)
        self.assertEqual(self.worker.audit['mismatches'], 0)
        self.assertEqual(self.worker.audit_marks[CODE], 1003)


class BudgetTest(WorkerHarness):
    async def test_prefetch_covers_the_whole_series_overnight_and_stops_before_the_open(self):
        w = self.worker;ledger = self.ledger;calls = []
        class Recovery:
            async def previous_minutes(self, code, day):
                calls.append(code)
                if code == OTHER:
                    ledger.save_coverage(code, day, {'complete': True, 'through': 1519});return False
                ledger.save_candle(code, bar(1000, day=day));ledger.save_coverage(code, day, {'complete': True, 'through': 1519})
                return True
        w.recovery = Recovery();self.now = at(0, 10)
        await w.prefetch_prior(DAY)
        self.assertEqual(calls, [CODE, OTHER])
        self.assertEqual({k: w.prefetch_state[k] for k in ('phase', 'processed', 'ready', 'empty', 'incomplete')},
                         {'phase': 'done', 'processed': 2, 'ready': 1, 'empty': 1, 'incomplete': 0})
        calls.clear();self.now = at(9, 10)
        await w.prefetch_prior(DAY)
        self.assertEqual(calls, []);self.assertEqual(w.prefetch_state['phase'], 'stopped_for_open')

    async def test_account_reconciliation_interval_follows_market_hours_and_exposure(self):
        w = self.worker
        self.assertEqual(w.reconcile_interval(at(10, 0)), 30)
        self.assertEqual(w.reconcile_interval(at(20, 0)), 300)
        self.ledger.begin('B', DAY, CODE, 'BUY', 1, D('.6'), D('.5'), 'ma120')
        self.assertEqual(w.reconcile_interval(at(20, 0)), 10)
        self.ledger.accepted('B', '1');self.ledger.cumulative_fill('1', 1, '.6', 2)
        self.assertEqual(w.reconcile_interval(at(10, 0)), 10)
        self.assertEqual(w.reconcile_interval(at(20, 0)), 300)


class SessionReconnectTest(unittest.IsolatedAsyncioTestCase):
    async def test_session_resumes_after_reconnect_without_rest_when_ticks_are_continuous(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory);ledger = Ledger(runtime/'db')
            worker = PaperWorker(PaperSettings(runtime=runtime, autostart=False))
            clock = {'now': at(9, 12)};worker.clock = lambda:clock['now'];worker.ledger = ledger
            ensured = []
            class Broker:
                credentials = PaperCredentials('p', 's', '12345678', 'user')
                async def orders(self, day):return [], {}
                async def balance(self):return [], {'ord_psbl_cash': '5000000'}
                async def order(self, *args, **kwargs):raise AssertionError('no order expected')
            class Recovery:
                async def previous_session(self, day):return '20261125'
                async def ensure(self, code, day, now):
                    ensured.append(code)
                    ledger.save_candle(code, bar(900));ledger.save_candle(code, bar(911))
                    return True
                async def previous_minutes(self, code, day):ledger.save_candle(code, bar(900, day=day));return True
            streams = [];updates = []
            class Stream:
                def __init__(self, broker, on_tick, on_notice, on_state):
                    self.tick = on_tick;self.state = on_state;self.connections = 0;streams.append(self)
                def update(self, codes):updates.append(codes)
                async def run(self, codes, stop):self.connections += 1;self.state('connected');await stop.wait()
            async def master(broker):return ITEMS
            worker.broker = Broker();worker.recovery = Recovery()
            with patch('backend.app.paper_trading.worker.weekly_master', side_effect=master), \
                 patch('backend.app.paper_trading.worker.PaperStream', Stream):
                task = asyncio.create_task(worker.session())
                try:
                    await until(lambda:worker.data_ready)
                    self.assertEqual(worker.subscribed, [CODE, OTHER])
                    # Candidates are added one by one on the same connection while the opening scan runs.
                    self.assertEqual(updates, [[CODE], [CODE, OTHER]])
                    for code in (CODE, OTHER):await worker.on_tick(code, clock['now'], D('.6'), 1, 1, D('.61'), D('.59'))
                    before = len(ensured)
                    worker.on_stream('disconnected');self.assertFalse(worker.data_ready)
                    worker.on_stream('connected')
                    for code in (CODE, OTHER):await worker.on_tick(code, clock['now'], D('.6'), 1, 2, D('.61'), D('.59'))
                    await until(lambda:worker.data_ready)
                    self.assertEqual(len(ensured), before)
                    self.assertEqual(len(streams), 1)
                    self.assertEqual(worker.snapshot()['marketData']['websocket']['reconnects'], 1)
                finally:
                    worker.stop_event.set()
                    await asyncio.wait_for(task, 3)
                    await worker.stop_tasks();ledger.close()


if __name__ == '__main__':unittest.main()
