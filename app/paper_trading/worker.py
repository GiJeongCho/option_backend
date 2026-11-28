"""A single sandbox worker owned by the backend lifespan."""
import asyncio
from collections import deque, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
import hashlib
from pathlib import Path
import re
import time

from .broker import BrokerError, OrderUncertain, PaperBroker
from .config import ConfigError, PaperCredentials, PaperSettings, VERSIONS
from .ledger import Ledger, order_number
from .market import KST, TickBars, HistoryError, weekly_master
from .recovery import DataRecovery
from .diagnostics import explanation,entry_gates,candidate_wait,read_report
from .trade_records import read_trades
from .strategy import MainSignals, tick
from .stream import PaperStream


class WorkerLock:
    def __init__(self,path):self.path=path;self.file=None
    def acquire(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.file=self.path.open('a+b');self.file.seek(0);self.file.write(b'0');self.file.flush();self.file.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            return True
        except OSError:self.file.close();self.file=None;return False
    def release(self):
        if self.file:self.file.close();self.file=None


def strike_of(name):
    """Strike from the master name, e.g. '위클리C 2611W4   760.0' -> 760.0."""
    match=re.search(r'(\d+(?:\.\d+)?)\s*$',str(name or ''))
    return Decimal(match.group(1)) if match and Decimal(match.group(1))>0 else None


def expiry_value(side,strike,index):
    """KOSPI200 option cash-settlement value (points) from the expiry-day closing index."""
    value=index-strike if side=='CALL' else strike-index
    return max(Decimal(0),value).quantize(Decimal('0.01'))


class PaperWorker:
    def __init__(self,settings=None,broker_factory=PaperBroker):
        self.settings=settings or PaperSettings.from_env()
        self.broker_factory=broker_factory
        self.clock=lambda:datetime.now(KST)
        self.stop_event=asyncio.Event()
        self.task=self.stream_task=self.risk_task=None
        self.stream_stop=None
        self.broker=self.ledger=self.signals=self.recovery=None
        self.universe=[];self.atm_codes=[];self.subscribed=[]
        self.quotes={};self.bars=TickBars()
        self.events=deque(maxlen=40)
        self.stream_state='disconnected';self.authenticated=False
        self.status='stopped';self.reason='백엔드 시작 시 모의투자 작업자가 실행됩니다.'
        self.progress={'current':0,'total':0};self.last_tick=None;self.last_reconcile=0
        self.halted=False;self.data_ready=False;self.recovery_needed=True
        self.available_cash=None;self.prior_date=None
        self.evaluated_until=910
        self.recovery_state={'phase':'waiting','previousDate':None,'missing':0,'lastCompletedAt':None}
        self.reconcile_lock=asyncio.Lock()
        self.history_lock=asyncio.Lock()
        self.lock=WorkerLock(self.settings.runtime/'worker.lock')
        # code -> monotonic time the live candles were found incomplete; repaired from REST.
        self.repair_codes={}
        self.full_ready=False;self.rebuild_due=False
        self.stream=None;self.reconnected_at=None
        self.stream_stats={'reconnects':0,'idleReconnects':0,'lastDisconnectAt':None,'lastConnectedAt':None}
        # client_ids whose order request is on the wire: neither unresolved nor recoverable yet.
        self.inflight=set()
        self.halt_detail='';self.repair_reasons={}
        self.audit_task=self.prefetch_task=None
        self.audit_marks={};self.audit_at={}
        self.audit={'checked':0,'mismatches':0,'lastCheckedAt':None,'lastMismatch':None}
        self.prefetch_state={'phase':'idle','previousDate':None,'processed':0,'total':0,'ready':0,'empty':0,'incomplete':0,'errors':0}

    @property
    def recovering(self):
        return self.recovery_needed or bool(self.repair_codes) or bool(self.bars.suspect)

    def event(self,code,message):
        event={'time':self.clock().isoformat(),'code':code,'message':message}
        if self.events and self.events[-1]['code']==code and self.events[-1]['message']==message:return
        self.events.append(event)
        if self.ledger:self.ledger.save_event(event)

    def note_entry(self,item,code=None):
        if not self.ledger:return
        now=self.clock()
        self.ledger.save_entry_decision(now.strftime('%Y%m%d'),self.settings.strategy,code,
            item['reason'],item['category'],item['title'],item['detail'],item['facts'],now.isoformat())

    def note_entry_gates(self):
        for item in entry_gates(self,self.clock()):self.note_entry(item)

    def entry_report(self,day=None,limit=150):return read_report(self,day,limit)
    def trade_report(self,day=None):return read_trades(self,day)

    def snapshot(self):
        return {'mode':'paper','status':self.status,'reason':self.reason,'strategy':self.settings.strategy,
                'targetMultiple':VERSIONS[self.settings.strategy],'authenticated':self.authenticated,'websocket':self.stream_state,
                'lastTickAt':self.last_tick,'progress':self.progress,'events':list(self.events)[-15:],
                'statistics':self.ledger.summary() if self.ledger else {'orders':0,'filledQuantity':0,'openQuantity':0,'realizedPnl':0},
                'autoStart':self.settings.autostart,'accountConfigured':bool(self.broker and self.broker.credentials.cano),
                'htsConfigured':bool(self.broker and self.broker.credentials.htsid),
                'tradingDate':self.clock().strftime('%Y%m%d'),'actualExpiry':self.universe[0].expiry if self.universe else None,
                'recovery':self.recovery_state,'dataReady':self.data_ready,'entryDiagnostics':self.entry_report(),
                'marketData':{'priceSource':'WebSocket','historySource':'REST',
                              'rest':self.broker.request_stats() if self.broker and hasattr(self.broker,'request_stats') else None,
                              'websocket':{**self.stream_stats,'subscribed':len(self.subscribed),
                                           'connections':getattr(self.stream,'connections',0) if self.stream else 0,
                                           'verifying':len(self.bars.suspect)},
                              'minuteCheck':{'method':'websocket_cumulative_volume','repairPending':len(self.repair_codes),
                                             'auditIntervalSeconds':self.settings.audit_seconds,**self.audit},
                              'prefetch':dict(self.prefetch_state)}}

    def start(self):
        if self.settings.autostart and not self.task:self.task=asyncio.create_task(self.run(),name='kis-paper-worker')

    async def stop_tasks(self):
        if self.stream_stop:self.stream_stop.set()
        if self.stream_task and not self.stream_task.done():
            # Let the stream leave its context manager so KIS sees a clean close before any reconnect.
            await asyncio.wait({self.stream_task},timeout=6)
        for name in ('audit_task','prefetch_task','risk_task','stream_task'):
            task=getattr(self,name)
            if task:
                task.cancel()
                try:await task
                except asyncio.CancelledError:pass
                except Exception:pass
                setattr(self,name,None)
        self.subscribed=[];self.stream=None

    async def close(self):
        self.stop_event.set()
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
        await self.stop_tasks()
        if self.broker:
            if self.ledger:
                self.ledger.set_meta('last_shutdown',self.clock().isoformat())
                for order in self.ledger.pending():
                    if order['side']=='BUY' and order['broker_id']:
                        try:await self.cancel_order(order,self.clock(),'SERVER_STOP')
                        except BrokerError:pass
            await self.broker.close()
        if self.ledger:self.ledger.close();self.ledger=None
        self.lock.release();self.status='stopped'

    async def run(self):
        if not self.lock.acquire():
            self.status='duplicate_worker';self.reason='동일 작업자가 이미 실행 중입니다.'
            return
        while not self.stop_event.is_set():
            try:
                self.ledger=Ledger(self.settings.runtime/'ledger.sqlite3')
                break
            except Exception as error:
                self.status='paused';self.reason='저장 원장 열기 재시도 중 · '+type(error).__name__
                self.event('LEDGER_RETRY',self.reason)
                await self.wait(5)
        else:return
        self.events.extend(self.ledger.events())
        self.event('RESUME','저장된 주문·체결·분봉을 확인하고 재개합니다.')
        attempt=0
        while not self.stop_event.is_set():
            try:
                credentials=PaperCredentials.load(self.settings.credentials_path)
                if credentials.cano:
                    self.ledger.bind(hashlib.sha256((credentials.appkey+':'+credentials.cano+':'+credentials.product).encode()).hexdigest())
                if self.broker:await self.broker.close()
                self.broker=self.broker_factory(credentials,self.settings.runtime)
                self.broker.on_rate_limit=lambda code,status:self.event('API_RATE_LIMIT',f'증권사 REST 유량 제한 · {code} · HTTP {status}')
                self.status='authenticating';self.reason='모의 인증 확인 중'
                self.authenticated=False;self.note_entry_gates()
                await self.broker.authenticate();self.authenticated=True
                if not credentials.cano or not credentials.htsid:
                    raise ConfigError('키 파일에 imitation_cano·imitation_htsid가 필요합니다.')
                self.recovery=DataRecovery(self.broker,self.ledger,lambda:self.clock())
                await self.session()
                attempt=0
            except asyncio.CancelledError:raise
            except (ConfigError,BrokerError,HistoryError) as error:
                self.status='waiting';self.reason=str(error);self.event('WAIT',self.reason)
                self.note_entry_gates()
                attempt+=1
            except Exception as error:
                self.status='paused';self.reason='자료 또는 원장 검증 대기 · '+type(error).__name__
                self.halted=True;self.event('VALIDATION',self.reason);attempt+=1
                self.note_entry_gates()
            finally:
                await self.stop_tasks()
            await self.wait(min(30,3*2**min(attempt,3)))

    async def wait(self,seconds):
        try:await asyncio.wait_for(self.stop_event.wait(),seconds)
        except asyncio.TimeoutError:pass

    async def configure_stream(self,codes):
        codes=sorted(set(codes))
        alive=self.stream_task and not self.stream_task.done()
        if alive and codes==self.subscribed:return
        if alive and self.stream is not None:
            # Register/unregister on the live connection; quotes and tick chains of kept codes stay valid.
            self.stream.update(codes)
            for code in set(self.subscribed)-set(codes):
                self.bars.drop(code);self.quotes.pop(code,None);self.repair_codes.pop(code,None)
            self.subscribed=codes;return
        if self.stream_task:
            self.stream_stop.set()
            if not self.stream_task.done():await asyncio.wait({self.stream_task},timeout=6)
            self.stream_task.cancel()
            try:await self.stream_task
            except asyncio.CancelledError:pass
            except Exception:pass
        self.quotes.clear();self.bars=TickBars()
        self.stream_state='connecting'
        self.subscribed=codes;self.stream_stop=asyncio.Event()
        self.stream=PaperStream(self.broker,self.on_tick,self.on_notice,self.on_stream)
        self.stream.idle_seconds=self.settings.stream_idle_seconds
        self.stream_task=asyncio.create_task(self.stream.run(codes,self.stream_stop))

    def exposure_codes(self):
        return {lot['code'] for lot in self.ledger.active_lots()}|{order['code'] for order in self.ledger.pending()}

    async def session(self):
        day=self.clock().strftime('%Y%m%d')
        self.data_ready=False;self.recovery_needed=True;self.halted=False;self.halt_detail=''
        self.prior_date=None;self.universe=[];self.atm_codes=[];self.signals=None
        self.evaluated_until=910
        self.full_ready=False;self.rebuild_due=False;self.repair_codes={}
        self.audit_marks={};self.audit_at={}
        self.recovery_state={'phase':'waiting','previousDate':None,'missing':0,'lastCompletedAt':None}
        await self.reconcile(day)
        codes=sorted(self.exposure_codes())
        if len(codes)>39:raise HistoryError('POSITION_SUBSCRIPTION_LIMIT')
        if codes:await self.configure_stream(codes)
        self.risk_task=asyncio.create_task(self.watch_positions(day),name='kis-paper-position-monitor')
        self.status='discovering';self.reason='위클리옵션·실제 만기·저장 상태 확인 중'
        while not self.stop_event.is_set() and self.clock().strftime('%Y%m%d')==day:
            try:
                all_instruments=await weekly_master(self.broker)
                break
            except asyncio.CancelledError:raise
            except Exception as error:
                if self.risk_task.done():await self.risk_task
                self.status='waiting';self.reason='종목표 조회 재시도 중 · 기존 보유분 관리 유지'
                self.event('MASTER_RETRY','종목표 재조회 대기 · '+type(error).__name__)
                await self.wait(5)
        else:return
        self.ledger.save_instruments(all_instruments)
        expiries=sorted({item.expiry for item in all_instruments if item.expiry>=day})
        if not expiries:raise HistoryError('ACTUAL_EXPIRY_UNCONFIRMED')
        self.universe=[item for item in all_instruments if item.expiry==expiries[0]]
        self.atm_codes=[item.code for item in self.universe if item.atm]
        self.signals=MainSignals(self.universe,day)
        codes=sorted(self.exposure_codes())
        if len(codes)>39:raise HistoryError('POSITION_SUBSCRIPTION_LIMIT')
        await self.configure_stream(codes+self.atm_codes[:max(0,39-len(codes))])
        while not self.stop_event.is_set() and self.clock().strftime('%Y%m%d')==day:
            try:
                self.prior_date=await self.recovery.previous_session(day)
                break
            except (BrokerError,HistoryError) as error:
                if self.risk_task.done():await self.risk_task
                self.status='data_required';self.reason='직전 거래일 확인 재시도 중'
                self.event('CALENDAR_RETRY',str(error));await self.wait(5)
        else:return
        self.recovery_state.update(previousDate=self.prior_date,phase='opening')
        self.ledger.set_meta('active_session',{'day':day,'expiry':expiries[0],'previousDate':self.prior_date})
        self.event('PREVIOUS_SESSION','갭보정 전일 분봉 기준일: '+self.prior_date)
        self.prefetch_task=asyncio.create_task(self.prefetch_prior(day),name='kis-paper-prior-prefetch')
        self.audit_task=asyncio.create_task(self.audit_loop(day),name='kis-paper-minute-audit')
        last_repair=0
        while not self.stop_event.is_set() and self.clock().strftime('%Y%m%d')==day:
            now=self.clock();minute=now.hour*100+now.minute
            if self.risk_task.done():await self.risk_task
            if minute<911:
                self.status='waiting_open';self.reason='09:00~09:10 확정 관측 봉 대기 · 시세 수집 중'
                await self.wait(1)
                continue
            self.finalize_ticks(now)
            self.expire_suspects()
            # Any unverified live candle blocks new entries until it is repaired.
            if self.recovering and self.data_ready:self.data_ready=False
            full=self.recovery_needed or not self.full_ready
            if (full or self.repair_codes) and minute<=1525 and time.monotonic()-last_repair>5:
                self.data_ready=False
                self.recovery_state['phase']='backfill'
                self.status='warming'
                self.reason='저장 지점 이후의 분봉과 전일 분봉 복구 중' if full else f'틱 누락 확인 {len(self.repair_codes)}종목 분봉 보충 중'
                ready=await self.warmup(day,None if full else dict(self.repair_codes))
                if ready:await self.after_ready(day)
                elif full:self.recovery_needed=True
                last_repair=time.monotonic()
            elif (not self.data_ready and self.full_ready and not self.recovering and self.stream_state=='connected'
                  and not self.signals.blocked):
                # Reconnected and every held candle was proven complete by tick continuity: no REST needed.
                self.recover_stops(self.clock());self.mark_ready()
            if self.rebuild_due and self.full_ready and not self.recovering:
                self.rebuild_due=False;self.rebuild_signals(self.clock())
            self.update_phase(self.clock())
            if self.data_ready and not self.halted and self.universe[0].expiry==day and self.stream_state=='connected':
                current_minute=int(self.clock().strftime('%H%M'))
                complete=sorted({m for bars in self.signals.bars.values() for m in bars if self.evaluated_until<m<current_minute})
                for m in complete:self.signals.evaluate(m);self.evaluated_until=m
                self.persist_signals(day)
                await self.manage_orders(self.clock())
            await self.wait(.5)

    def mark_ready(self):
        self.data_ready=True
        self.recovery_state.update(phase='ready',lastCompletedAt=self.clock().isoformat(),missing=0)

    async def after_ready(self,day):
        self.rebuild_signals(self.clock())
        await self.reconcile(day)
        self.recover_stops(self.clock())
        wanted=sorted(set(self.signals.p0)|self.exposure_codes())
        if len(wanted)>39:
            self.signals.blocked=f'P0 적격·보유 {len(wanted)}종목: 구독 한도 초과, 신규 매수 대기'
            wanted=sorted(self.exposure_codes())
        if len(wanted)>39:raise HistoryError('POSITION_SUBSCRIPTION_LIMIT')
        await self.configure_stream(wanted+self.atm_codes[:max(0,39-len(wanted))])
        blocked=bool(self.signals.blocked)
        self.recovery_needed=blocked;self.full_ready=not blocked;self.rebuild_due=False
        self.repair_codes={code:flagged for code,flagged in self.repair_codes.items() if self.relevant(code)}
        if not blocked and not self.recovering:self.mark_ready()
        else:self.data_ready=False

    def relevant(self,code):
        return code in self.exposure_codes() or bool(self.signals and code in self.signals.p0)

    def flag_repair(self,codes,reason='틱 누락·늦은 틱'):
        for code in codes:
            # Until P0 is frozen every flag is kept; after_ready drops the codes that turn out irrelevant.
            if not self.full_ready or self.relevant(code):
                if code not in self.repair_codes:self.repair_reasons[code]=reason
                self.repair_codes.setdefault(code,time.monotonic())

    def accept_candle(self,code,candle):
        if candle.valid():
            self.ledger.save_candle(code,candle)
            if self.signals:self.signals.add(code,candle)
            return
        coverage=self.ledger.coverage(code,candle.date) or {}
        # REST already holds this minute (fetched after it closed): keep that and ignore the partial one.
        if coverage.get('complete') and coverage.get('through',0)>=candle.minute:return
        self.flag_repair([code],f'{candle.minute//100:02d}:{candle.minute%100:02d} 불완전 분봉')

    def finalize_ticks(self,now):
        for code,candle in self.bars.flush(now):self.accept_candle(code,candle)
        self.flag_repair(self.bars.take_repairs())

    def expire_suspects(self,wait_seconds=3):
        """Codes without a verifying tick shortly after reconnecting are checked from REST."""
        if not self.bars.suspect or self.stream_state!='connected' or self.reconnected_at is None:return
        if time.monotonic()-self.reconnected_at<wait_seconds:return
        for code in sorted(self.bars.suspect):
            self.bars.resolve(code);self.flag_repair([code],'재연결 후 체결 없음')

    def update_phase(self,now):
        minute=now.hour*100+now.minute
        if self.halted:
            self.status='reconciliation_required'
            self.reason='주문·잔고 대조가 끝날 때까지 신규 주문 대기'+(' · '+self.halt_detail if self.halt_detail else '')
        elif minute>1519 and self.ledger.active_lots():
            self.status='settlement_required';self.reason='장 종료 후 잔여 포지션·만기결제 확인 필요'
        elif minute>1519 or minute<900:
            self.status='market_closed';self.reason='정규장 종료 · 자료와 원장 보존'
        elif self.universe[0].expiry!=now.strftime('%Y%m%d'):
            self.status='collecting';self.reason='시세·전일 분봉 수집 중 · 실제 만기 '+self.universe[0].expiry
        elif not self.data_ready:
            self.status='data_required'
            if self.bars.suspect:self.reason=f'시세 재연결 · 끊긴 동안 체결 확인 {len(self.bars.suspect)}종목'
            else:self.reason=self.signals.blocked or '누락 분봉 복구 완료 대기'
        elif self.stream_state!='connected':
            self.status='reconnecting';self.reason='실시간 구독 응답·분봉 복구 대기'
        else:
            self.status='running';self.reason='주문·잔고·분봉 대조 완료 · 현재 시세로 모의매매'

    def reconcile_interval(self,now):
        """Seconds between account/order reconciliations; fills and order actions force an immediate one."""
        minute=now.hour*100+now.minute
        if self.ledger.pending():return 10
        if 840<=minute<=1545:return 10 if self.ledger.active_lots() else 30
        return 300

    async def watch_positions(self,day):
        while not self.stop_event.is_set() and self.clock().strftime('%Y%m%d')==day:
            try:
                if time.monotonic()-self.last_reconcile>self.reconcile_interval(self.clock()):await self.reconcile(day)
                now=self.clock()
                await self.cancel_pending_entries(now)
                if not self.halted:await self.manage_exits(now)
            except asyncio.CancelledError:raise
            except BrokerError as error:
                self.halted=True;self.last_reconcile=0;self.halt_detail='계좌 조회 실패 · 재시도 중'
                self.event('ACCOUNT_RETRY',str(error))
                now=self.clock();minute=now.hour*100+now.minute
                await self.wait(3 if 840<=minute<=1545 or self.ledger.pending() else 60)
            except (ValueError,TypeError,ArithmeticError) as error:
                self.halted=True;self.last_reconcile=0
                self.event('ACCOUNT_VALIDATION',type(error).__name__)
                await self.wait(5)
            self.note_entry_gates()
            await self.wait(.5)

    async def warmup(self,day,targets=None):
        async with self.history_lock:
            if targets is not None:return await self.repair(day,targets)
            return await self.full_warmup(day)

    async def repair(self,day,targets):
        """REST backfill for the codes whose live candles could not be verified."""
        missing=[];exposure=self.exposure_codes()
        listed=[f'{code}({self.repair_reasons.get(code,"확인 필요")})' for code in sorted(targets)]
        self.event('MINUTE_REPAIR','분봉 REST 보충 '+', '.join(listed[:6])+(f' 외 {len(listed)-6}종목' if len(listed)>6 else ''))
        for code in sorted(targets,key=lambda code:(code not in exposure,code)):
            started=time.monotonic()
            try:ready=await self.recovery.ensure(code,day,self.clock())
            except (BrokerError,HistoryError) as error:
                missing.append(code);self.event('BACKFILL_RETRY',code+' · '+str(error));continue
            if not ready:missing.append(code);continue
            flagged=self.repair_codes.get(code)
            if flagged is not None and flagged<=started:del self.repair_codes[code]
            if self.stop_event.is_set():return False
        self.recovery_state['missing']=len(missing)
        if missing:self.recovery_state['phase']='retrying'
        return not missing

    async def full_warmup(self,day):
        if self.prior_date is None:self.prior_date=await self.recovery.previous_session(day)
        opening=datetime.strptime(day,'%Y%m%d').replace(tzinfo=KST,hour=9,minute=11)
        missing=[];eligible=[];refreshed={}
        # Known exposure gets its gap checked before scanning the entire entry universe.
        for code in sorted(self.exposure_codes()):
            try:
                refreshed.setdefault(code,time.monotonic())
                await self.recovery.ensure(code,day,self.clock())
                self.recover_stops(self.clock())
            except (BrokerError,HistoryError) as error:
                missing.append(code);self.event('POSITION_BACKFILL_RETRY',code+' · '+str(error))
        self.progress={'current':0,'total':len(self.universe)}
        for index,item in enumerate(self.universe,1):
            try:
                done=await self.recovery.ensure(item.code,day,opening)
                if not done:
                    missing.append(item.code)
                    self.note_entry(explanation('OPENING_DATA_INCOMPLETE','P0 관측 구간 분봉 미완료','09:00~09:10 실제 분봉 조회가 끝나지 않아 P0·반대 짝을 확정하지 못했습니다.'),item.code)
                bars=self.ledger.candles(item.code,day)
                if any(900<=m<=910 and any(Decimal('.4')<=p<=Decimal('1.2') for p in (b.open,b.close,b.high,b.low)) for m,b in bars.items()):
                    eligible.append(item.code)
                    # Subscribe each candidate as soon as it is found, so its live candles start minutes
                    # before the REST catch-up below covers the partial first minute.
                    wanted=sorted(set(eligible)|self.exposure_codes())
                    if len(wanted)<=39:await self.configure_stream(wanted+self.atm_codes[:max(0,39-len(wanted))])
            except (BrokerError,HistoryError) as error:
                missing.append(item.code);self.event('BACKFILL_RETRY',item.code+' · '+str(error))
            self.progress={'current':index,'total':len(self.universe)}
            if self.stop_event.is_set():return False
        codes=sorted(set(eligible)|self.exposure_codes())
        for code in codes:
            try:
                refreshed.setdefault(code,time.monotonic())
                current=await self.recovery.ensure(code,day,self.clock())
                prior=await self.recovery.previous_minutes(code,self.prior_date)
                if not current or (code in eligible and not prior):missing.append(code)
                if not current:self.note_entry(explanation('CURRENT_MINUTES_INCOMPLETE','당일 분봉 복구 미완료','누락된 당일 분봉의 조회가 끝나지 않아 신호 재구성을 대기합니다.'),code)
                if code in eligible and not prior:
                    detail=self.recovery.detail(code,self.prior_date) if hasattr(self.recovery,'detail') else {'message':'전일 분봉 복구 대기','result':'PENDING','nextRetryAt':None}
                    message=f'전일 {self.prior_date}: {detail["message"]}.'
                    if detail.get('nextRetryAt'):
                        retry_at=datetime.fromisoformat(detail['nextRetryAt']).astimezone(KST)
                        message+=' 재조회 예정 '+retry_at.strftime('%H:%M:%S')+' (한국시간).'
                    self.note_entry(explanation('PRIOR_MINUTES_MISSING',detail['message'],message,previousDate=self.prior_date,**detail),code)
            except (BrokerError,HistoryError) as error:
                missing.append(code);self.event('BACKFILL_RETRY',code+' · '+str(error))
            if self.stop_event.is_set():return False
        for code,started in refreshed.items():
            flagged=self.repair_codes.get(code)
            if flagged is not None and flagged<=started and code not in missing:del self.repair_codes[code]
        self.recovery_state['missing']=len(set(missing))
        if missing:
            self.signals.blocked=f'누락·미완료 분봉 {len(set(missing))}종목 · 자동 보충 대기'
            self.recovery_state['phase']='retrying'
        return not missing

    async def prefetch_prior(self,day,cutoff=910,passes=3):
        """Fetch the previous session for the whole expiry series overnight, so the open only scans 09:00~09:10."""
        codes=[item.code for item in self.universe]
        state=self.prefetch_state={'phase':'running','previousDate':self.prior_date,'processed':0,'total':len(codes),
                                   'ready':0,'empty':0,'incomplete':0,'errors':0}
        todo=list(codes)
        for attempt in range(passes):
            retry=[]
            for code in todo:
                if self.stop_event.is_set() or self.clock().strftime('%Y%m%d')!=day:return
                now=self.clock()
                if now.hour*100+now.minute>=cutoff:
                    state['phase']='stopped_for_open';return
                try:
                    async with self.history_lock:ready=await self.recovery.previous_minutes(code,self.prior_date)
                except (BrokerError,HistoryError) as error:
                    ready=False;state['errors']+=1
                    self.event('PREFETCH_RETRY','전일 분봉 선수집 재시도 · '+str(error))
                    await self.wait(5)
                if attempt==0:state['processed']+=1
                coverage=self.ledger.coverage(code,self.prior_date) or {}
                if not ready and not coverage.get('complete'):retry.append(code)
            state.update(ready=sum(bool(self.ledger.candles(code,self.prior_date)) for code in codes),incomplete=len(retry))
            state['empty']=len(codes)-state['ready']-len(retry)
            if not retry:break
            todo=retry
            if attempt<passes-1:await self.wait(60)
        state['phase']='done' if not retry else 'incomplete'

    async def audit_loop(self,day):
        """Cross-check live candles against REST in the background, one code at a time."""
        while not self.stop_event.is_set() and self.clock().strftime('%Y%m%d')==day:
            await self.wait(self.settings.audit_seconds)
            now=self.clock();minute=now.hour*100+now.minute
            if not 911<=minute<=1525 or not self.full_ready or not self.data_ready or self.recovering or not self.signals:continue
            code=self.next_audit_code(now)
            if not code:continue
            try:await self.audit_code(code,day)
            except asyncio.CancelledError:raise
            except (BrokerError,HistoryError) as error:self.event('AUDIT_RETRY',code+' · '+str(error))
            except Exception as error:self.event('AUDIT_RETRY',code+' · '+type(error).__name__)

    def next_audit_code(self,now):
        through=int((now-timedelta(minutes=2)).strftime('%H%M'))
        exposure=self.exposure_codes();focus=set()
        for code,plan in self.signals.plans.items():focus|={code,plan['pair']}
        candidates=[]
        for code in set(self.signals.p0)|exposure:
            minutes=[m for m in (self.signals.bars.get(code) or {}) if m<=through]
            if not minutes:continue
            mark=self.audit_marks.get(code)
            if mark is None:mark=(self.ledger.coverage(code,now.strftime('%Y%m%d')) or {}).get('through',0)
            if max(minutes)<=mark:continue
            tier=0 if code in exposure else 1 if code in focus else 2
            candidates.append((tier,self.audit_at.get(code,0),code))
        return min(candidates)[2] if candidates else None

    async def audit_code(self,code,day):
        async with self.history_lock:
            now=self.clock()
            # Only minutes closed for over a minute are compared, so REST has published them.
            asof=now-timedelta(minutes=1);through=int((asof-timedelta(minutes=1)).strftime('%H%M'))
            before=self.ledger.candles(code,day)
            ready=await self.recovery.ensure(code,day,asof)
            after=self.ledger.candles(code,day)
        self.audit_at[code]=time.monotonic()
        if not ready:return
        changed=sorted(m for m in set(before)|set(after) if m<=through and before.get(m)!=after.get(m))
        self.audit_marks[code]=through
        self.audit.update(checked=self.audit['checked']+1,lastCheckedAt=self.clock().isoformat())
        if changed:
            labels=', '.join(f'{m//100:02d}:{m%100:02d}' for m in changed[:5])
            self.audit.update(mismatches=self.audit['mismatches']+1,
                              lastMismatch={'code':code,'count':len(changed),'minutes':changed[:5],'at':self.clock().isoformat()})
            self.event('AUDIT_MISMATCH',f'{code} · REST 대조 불일치 {len(changed)}개 분봉({labels}) · REST 값으로 교체하고 신호 재구성')
            self.rebuild_due=True

    def rebuild_signals(self,now):
        day=now.strftime('%Y%m%d')
        model=MainSignals(self.universe,day)
        for item in self.universe:
            for candle in self.ledger.candles(item.code,day).values():model.add(item.code,candle)
            model.prior[item.code]=self.ledger.candles(item.code,self.prior_date)
        model.freeze()
        p0={code:str(value) for code,value in model.p0.items()}
        saved=self.ledger.meta('p0:'+day)
        if saved is not None and (set(saved)!=set(p0) or any(Decimal(saved[k])!=Decimal(p0[k]) for k in p0)):
            raise HistoryError('FROZEN_P0_CHANGED')
        if saved is None and p0:self.ledger.set_meta('p0:'+day,p0)
        for minute in sorted({m for bars in model.bars.values() for m in bars if 911<=m<int(now.strftime('%H%M'))}):
            model.evaluate(minute)
        for code,context in self.ledger.signal_contexts(day).items():
            plan=model.plans.get(code)
            if plan is None or any(plan[k]!=context[k] for k in ('signal','pair','branch')):
                raise HistoryError('SAVED_SIGNAL_RECONSTRUCTION_MISMATCH')
            if context.get('activation') is not None and plan['activation']!=context['activation']:
                raise HistoryError('SAVED_ACTIVATION_RECONSTRUCTION_MISMATCH')
        self.signals=model
        self.evaluated_until=int((now-timedelta(minutes=1)).strftime('%H%M'))
        self.persist_signals(day)
        self.ledger.set_meta('last_rebuilt:'+day,now.isoformat())
        self.event('RECOVERED','확정 분봉으로 P0·고정 짝·반토막·MA120 신호를 재구성했습니다.')

    def persist_signals(self,day):
        for code,plan in self.signals.plans.items():
            context={**plan,'p0':str(self.signals.p0[code]),'pairP0':str(self.signals.p0[plan['pair']]),
                     'decisionClose':str(self.signals.bars[code][plan['signal']].close),
                     'oppositeClose':str(self.signals.bars[plan['pair']][plan['signal']].close)}
            if self.ledger.save_signal(day,code,context):
                self.event('SIGNAL',f'{code} · {plan["branch"]} · 신호 {plan["signal"]} · 활성화 {plan["activation"]}')

    def recover_stops(self,now):
        day=now.strftime('%Y%m%d');minute=now.hour*100+now.minute
        for lot in self.ledger.active_lots():
            seen=self.ledger.meta('monitored:'+str(lot['id']))
            if lot['stop'] is None or not seen:continue
            last=datetime.fromisoformat(seen).astimezone(KST)
            if last.strftime('%Y%m%d')!=day:continue
            start=last.hour*100+last.minute
            bars=self.ledger.candles(lot['code'],day)
            touched=sorted(m for m,b in bars.items() if start<m<minute and b.low<=Decimal(lot['stop']))
            if touched:
                self.ledger.request_exit(lot['id'],day,touched[0],'RECOVERED_STOP')
                self.event('GAP_STOP',lot['code']+' · 누락 구간 손절 확인 · 재개 시 실제 시장가로 청산')

    def on_stream(self,state):
        if state=='subscription_ack':return
        if state.startswith('error:'):
            detail=state[6:]
            if detail=='NO_DATA':
                self.stream_stats['idleReconnects']+=1
                detail=f'NO_DATA · 장중 시세 무수신 감지 · 연결을 닫고 재접속'
            self.event('STREAM_ERROR',detail);return
        self.stream_state=state
        if state=='connected':
            self.stream_stats['lastConnectedAt']=self.clock().isoformat()
            self.reconnected_at=time.monotonic()
        if state=='disconnected':
            # Keep the tick chains: the first tick after reconnecting proves whether trades were missed.
            self.quotes.clear();self.bars.mark_outage()
            self.data_ready=False;self.reconnected_at=None
            self.recovery_state['phase']='disconnected'
            self.stream_stats.update(reconnects=self.stream_stats['reconnects']+1,lastDisconnectAt=self.clock().isoformat())
            self.event('RECONNECT','시세 단절: 재연결 후 누적거래량으로 끊긴 동안의 체결을 확인하고, 확인되지 않는 종목만 REST로 보충')

    async def on_tick(self,code,when,price,volume,cumulative,ask,bid):
        now=self.clock();minute=when.hour*100+when.minute
        if code not in self.subscribed:return
        if when.strftime('%Y%m%d')!=now.strftime('%Y%m%d') or abs((now-when).total_seconds())>5:return
        if volume<=0 or not price.is_finite() or price<=0:return
        if 845<=minute<900:
            # Pre-open trades only extend the cumulative-volume chain.
            self.bars.push(code,when,price,volume,cumulative);return
        if not 900<=minute<=1519:return
        if not ask.is_finite() or not bid.is_finite() or ask<0 or bid<0:return
        self.last_tick=when.isoformat()
        self.quotes[code]=(price,ask,bid,time.monotonic())
        candle=self.bars.push(code,when,price,volume,cumulative)
        self.flag_repair(self.bars.take_repairs())
        if candle:self.accept_candle(code,candle)

    async def on_notice(self,fields):
        self.last_reconcile=0

    @staticmethod
    def same_unknown_order(local,row):
        if not local.get('submitted_at'):return False
        code=str(row.get('shtn_pdno') or row.get('pdno') or '')
        side=str(row.get('sll_buy_dvsn_cd') or row.get('sll_buy_dvsn') or '')
        qty=row.get('ord_qty');price=row.get('ord_idx',row.get('ord_unpr',row.get('unit_price')))
        hour=str(row.get('ord_tmd') or '').zfill(6)
        if code!=local['code'] or side!=('02' if local['side']=='BUY' else '01') or qty is None or price is None:return False
        if int(qty)!=local['qty'] or Decimal(str(price))!=(Decimal(0) if local['reason'] in ('STOP','RECOVERED_STOP','SESSION_CLOSE') else Decimal(local['price'])):return False
        if str(row.get('orgn_odno') or '0').strip('0 '):return False
        try:
            sent=datetime.fromisoformat(local['submitted_at']).astimezone(KST)
            observed=datetime.strptime(local['day']+hour,'%Y%m%d%H%M%S').replace(tzinfo=KST)
        except ValueError:return False
        return 0<=(observed-sent).total_seconds()<=30

    async def reconcile(self,day):
        async with self.reconcile_lock:
            pending=self.ledger.pending()
            dates=sorted({day}|{order['day'] for order in pending})
            queries={}
            for date in dates:queries[date]=(await self.broker.orders(date))[0]
            # Re-read after the queries: orders submitted meanwhile already carry their number,
            # and requests still on the wire are left to submit().
            pending=[order for order in self.ledger.pending() if order['day'] in queries and order['client_id'] not in self.inflight]
            missing_known=False
            used={(row['day'],order_number(row['broker_id'])) for row in self.ledger.db.execute('SELECT day,broker_id FROM orders WHERE broker_id IS NOT NULL')}
            for local in pending:
                rows=queries[local['day']]
                if not local['broker_id']:
                    candidates=[r for r in rows if self.same_unknown_order(local,r) and
                                (local['day'],order_number(r.get('odno') or r.get('ODNO'))) not in used]
                    if len(candidates)==1:
                        # Stored in the order-reply format (10-digit, zero padded), which the cancel API accepted.
                        number=order_number(candidates[0].get('odno') or candidates[0].get('ODNO')).zfill(10)
                        self.ledger.accepted(local['client_id'],number);local['broker_id']=number
                        used.add((local['day'],order_number(number)))
                        self.event('ORDER_RECOVERED',local['code']+' · 응답 유실 주문을 단일 후보 대조로 복구')
                        if local['side']=='BUY':self.note_entry(explanation('ORDER_RECOVERED','응답 유실 주문의 접수 확인','증권사 주문 조회에서 단일 일치 후보를 찾아 기존 주문의 접수를 확인했습니다. 새 주문은 보내지 않았습니다.',category='submitted'),local['code'])
                    else:
                        if local['side']=='BUY':self.note_entry(explanation('ORDER_RESPONSE_UNKNOWN','주문 접수 여부 확인 대기',f'증권사 조회의 일치 후보가 {len(candidates)}건이어서 기존 요청의 접수 여부를 확정하지 못했습니다. 중복 주문을 보내지 않습니다.',category='unknown',matchingCandidates=len(candidates)),local['code'])
                        continue
                matches=[r for r in rows if order_number(r.get('odno') or r.get('ODNO'))==order_number(local['broker_id'])]
                if len(matches)!=1:
                    missing_known=True
                    if local['side']=='BUY':self.note_entry(explanation('ORDER_QUERY_WAIT','접수 주문 조회 결과 대기','접수된 주문이 증권사 조회에서 유일하게 확인되지 않아 체결·잔량 확인을 기다립니다.',category='unknown'),local['code'])
                    continue
                row=matches[0];qty=row.get('tot_ccld_qty',row.get('ccld_qty'))
                average=row.get('avg_idx',row.get('avg_prvs',row.get('avg_ccld_unpr')))
                if qty is None or (int(qty)>0 and average is None):raise BrokerError('ORDER_SCHEMA')
                terminal=(str(row.get('cncl_yn',''))=='Y' or int(row.get('rjct_qty') or 0)>0 or
                          (row.get('qty') is not None and int(row['qty'])==0 and int(qty)<local['qty']))
                changed=self.ledger.cumulative_fill(local['broker_id'],int(qty),average or '0',VERSIONS[self.settings.strategy],terminal,day=local['day'],confirmed_at=self.clock().isoformat())
                if changed:self.event('FILL',f'{local["code"]} {local["side"]} 누적 체결 {qty}계약 · 계좌 조회 확인')
                if local['side']=='BUY':
                    if not terminal and int(qty)<local['qty']:
                        detail=f'{local["qty"]}계약 주문 중 확인된 체결 {qty}계약, 남은 수량 {local["qty"]-int(qty)}계약입니다. 미체결 잔여 수량은 실제 매수로 합산하지 않습니다.'
                        self.note_entry(explanation('ORDER_WORKING','매수 주문 잔여 체결 대기',detail,category='unfilled',filledQuantity=int(qty),remaining=local['qty']-int(qty)),local['code'])
                    if changed:
                        self.note_entry(explanation('ENTRY_FILLED','매수 체결 확인',f'증권사 조회로 누적 {qty}계약 체결을 확인했습니다.',category='filled',filledQuantity=int(qty)),local['code'])
                    if terminal and int(qty)==0:
                        cancel=self.ledger.meta('cancel:'+local['client_id'],{})
                        detail='증권사 조회에서 체결 없이 주문이 종결된 것을 확인했습니다.'
                        if cancel.get('cause'):detail+=' 취소 계기: '+self.cancel_label(cancel['cause'])
                        if int(row.get('rjct_qty') or 0)>0:
                            self.ledger.state(local['client_id'],'REJECTED')
                            self.note_entry(explanation('BROKER_REJECTED','증권사 매수 주문 거절','주문 접수 후 증권사 조회에서 거절·체결 0계약으로 확인되었습니다.',category='rejected'),local['code'])
                        else:self.note_entry(explanation('ORDER_UNFILLED_CLOSED','체결 없이 주문 종결',detail,category='unfilled'),local['code'])
                    elif terminal and int(qty)<local['qty']:
                        self.note_entry(explanation('PARTIAL_FILL_CLOSED','일부 체결 후 잔여 주문 종결',f'{local["qty"]}계약 중 {qty}계약만 체결되고 잔여 주문이 종결되었습니다.',category='filled',filledQuantity=int(qty),orderQuantity=local['qty']),local['code'])
                if local['status']=='CANCEL_PENDING' and not terminal and int(qty)<local['qty']:
                    cancel=self.ledger.meta('cancel:'+local['client_id'])
                    if cancel and (self.clock()-datetime.fromisoformat(cancel['sentAt'])).total_seconds()>30:
                        self.ledger.state(local['client_id'],'PARTIAL' if int(qty)>0 else 'ACCEPTED')
            balances,summary=await self.broker.balance()
            if isinstance(summary,list):summary=summary[0] if summary else {}
            cash=summary.get('ord_psbl_cash')
            self.available_cash=Decimal(str(cash)) if cash is not None else None
            actual=defaultdict(int)
            for row in balances:
                qty=row.get('cblc_qty')
                if qty is None:raise BrokerError('BALANCE_SCHEMA')
                if int(qty)>0:
                    if '매도' in str(row.get('sll_buy_dvsn_name','')):raise BrokerError('UNEXPECTED_SHORT_POSITION')
                    actual[str(row.get('shtn_pdno') or row.get('pdno'))]+=int(qty)
            settlement_wait=await self.settle_expired(day,actual)
            expected=defaultdict(int)
            for lot in self.ledger.active_lots():expected[lot['code']]+=lot['remaining']
            unresolved=any(p['status'] in ('SUBMITTING','UNKNOWN') and p['client_id'] not in self.inflight for p in self.ledger.pending())
            overdue=any(lot['day']<day for lot in self.ledger.active_lots())
            old_pending=any(p['day']<day for p in self.ledger.pending())
            mismatch=dict(actual)!=dict(expected)
            self.halted=mismatch or unresolved or overdue or old_pending or missing_known
            causes=[]
            if missing_known:causes.append('접수 주문이 증권사 조회에서 확인되지 않음')
            if unresolved:causes.append('접수 여부 불명확 주문')
            if old_pending:causes.append('이전 날짜 미종결 주문')
            if overdue:causes.append('만기 지난 보유 결제 대기('+', '.join(settlement_wait or ['확인 중'])+')')
            if mismatch:
                codes=sorted(set(actual)|set(expected))
                causes.append('잔고·원장 수량 불일치 '+', '.join(f'{c} 계좌 {actual.get(c,0)}/원장 {expected.get(c,0)}' for c in codes if actual.get(c,0)!=expected.get(c,0)))
            self.halt_detail=' · '.join(causes)
            if self.halted:
                self.status='reconciliation_required'
                self.reason='브로커 잔고·미확인 주문 대조 대기 · 중복 주문하지 않습니다.'
            self.last_reconcile=time.monotonic()

    async def settle_expired(self,day,actual):
        """Close lots held past their expiry at the cash-settlement value.

        Only after the broker no longer holds the code (the exchange settled it). The value is
        intrinsic: KOSPI200 close of the expiry date against the strike. Returns what is still waiting.
        """
        waiting=[];instruments=None
        for lot in self.ledger.active_lots():
            if lot['day']>=day:continue
            if instruments is None:instruments={item.code:item for item in self.ledger.load_instruments()}
            item=instruments.get(lot['code'])
            if not item or item.expiry>=day:
                waiting.append(f'{lot["code"]} 만기 정보 없음' if not item else f'{lot["code"]} 만기 {item.expiry} 전');continue
            if actual.get(lot['code'],0)>0:
                waiting.append(f'{lot["code"]} 증권사 잔고에 아직 {actual[lot["code"]]}계약');continue
            strike=strike_of(item.name)
            try:index=await self.broker.index_close(item.expiry) if strike is not None else None
            except BrokerError as error:
                waiting.append(f'{lot["code"]} KOSPI200 종가 조회 실패 {error.code}');continue
            if strike is None or index is None:
                waiting.append(f'{lot["code"]} '+('행사가 확인 불가' if strike is None else f'{item.expiry} KOSPI200 종가 없음'));continue
            price=expiry_value(item.side,strike,index);quantity=lot['remaining']
            pnl=self.ledger.settle_expired(lot['id'],price,self.clock().isoformat())
            if pnl is not None:
                self.event('EXPIRY_SETTLED',f'{lot["code"]} {quantity}계약 만기 결제 · {item.expiry} KOSPI200 {index} · 행사가 {strike} · '
                                            f'결제가 {price} · 실현손익 {pnl:,.0f}원')
        return waiting

    async def submit(self,client_id,code,side,quantity,price,p0,reason,lot_id=None,market=False):
        if self.halted:
            if side=='BUY':self.note_entry(explanation('ACCOUNT_CHECK','주문·잔고 대조 대기','계좌 대조가 끝나지 않아 신규 매수 주문을 제출하지 않았습니다.'+(' 사유: '+self.halt_detail if self.halt_detail else '')),code)
            return
        now=self.clock();day=now.strftime('%Y%m%d')
        if not self.ledger.begin(client_id,day,code,side,quantity,price,p0,reason,lot_id,VERSIONS[self.settings.strategy],now.isoformat()):
            if side=='BUY':self.note_entry(explanation('DUPLICATE_ORDER','같은 매수 의도가 이미 존재','중단·재실행 또는 재조회로 같은 주문을 중복 제출하지 않습니다.',category='excluded'),code)
            return
        self.inflight.add(client_id)
        try:
            number=await self.broker.order(code,side,quantity,price,market=market)
            self.ledger.accepted(client_id,number)
            self.event('ORDER',f'{code} {side} {quantity}계약 주문 접수 · 체결 미확정')
            if side=='BUY':self.note_entry(explanation('ORDER_ACCEPTED','매수 주문 접수 · 체결 대기',f'{price}에 {quantity}계약을 주문했습니다. 접수 응답만 받았으며 실제 체결은 아직 확인하지 않았습니다.',category='submitted',quantity=quantity,price=str(price)),code)
            if side=='BUY' and self.available_cash is not None:self.available_cash-=quantity*(price*250000+500)
            self.last_reconcile=0
        except asyncio.CancelledError:
            self.ledger.state(client_id,'UNKNOWN')
            if side=='BUY':self.note_entry(explanation('ORDER_RESPONSE_UNKNOWN','주문 응답 확인 필요','주문 전송 중 작업이 중단되어 접수 여부를 조회로 확인해야 합니다. 중복 제출하지 않습니다.',category='unknown'),code)
            raise
        except OrderUncertain:
            self.ledger.state(client_id,'UNKNOWN');self.halted=True;self.last_reconcile=0
            self.halt_detail='주문 응답 불명확 · 증권사 주문 조회로 확인 중'
            self.status='reconciliation_required';self.reason='주문 응답 불명확 · 계좌 조회로 복구 대기'
            if side=='BUY':self.note_entry(explanation('ORDER_RESPONSE_UNKNOWN','주문 응답 확인 필요','접수 응답을 확인하지 못했습니다. 증권사 주문 내역과 대조할 때까지 새로 제출하지 않습니다.',category='unknown'),code)
        except BrokerError as error:
            self.ledger.state(client_id,'REJECTED');self.event('REJECTED',str(error))
            if side=='BUY':self.note_entry(explanation('BROKER_REJECTED','증권사 매수 주문 거절',f'모의 주문이 거절되었습니다. API 코드 {error.code}, HTTP {error.status}.',category='rejected',apiCode=error.code),code)
        finally:
            self.inflight.discard(client_id)

    async def manage_orders(self,now):
        minute=now.hour*100+now.minute;day=now.strftime('%Y%m%d')
        if self.halted:self.note_entry_gates();return
        if any(order['status'] in ('SUBMITTING','UNKNOWN') and order['client_id'] not in self.inflight for order in self.ledger.pending()):
            self.halted=True;self.halt_detail='접수 여부 불명확 주문';self.note_entry_gates();return
        if not 912<=minute<=1100:self.note_entry_gates();return
        for code in self.signals.p0:
            item=candidate_wait(self.signals,code,minute)
            if item:self.note_entry(item,code)
        for code in self.signals.ready(minute):
            pending=[order for order in self.ledger.pending() if order['side']=='BUY' and order['code']==code]
            if pending:
                cancelling=any(order['status']=='CANCEL_PENDING' for order in pending)
                title='기존 매수 주문 취소 확인 대기' if cancelling else '기존 매수 주문의 잔여 체결 대기'
                self.note_entry(explanation('PENDING_BUY',title,'동일 종목의 미체결·부분체결 주문이 남아 있어 추가 주문을 제출하지 않습니다.',category='unfilled',remaining=sum(order['qty']-order['filled'] for order in pending)),code)
                continue
            rows=self.ledger.db.execute("SELECT client_id FROM orders WHERE day=? AND code=? AND side='BUY'",(day,code))
            if any(row[0].endswith(':BUY:'+str(minute)) for row in rows):
                self.note_entry(explanation('MINUTE_ALREADY_ORDERED','이 분에 이미 매수 주문을 시도함','같은 종목·같은 분의 추가 주문을 중복 제출하지 않습니다.',category='excluded'),code);continue
            quote=self.quotes.get(code)
            if not quote:
                self.note_entry(explanation('NO_LIVE_QUOTE','이 종목의 실시간 시세 미수신','신호는 있지만 현재 주문가격으로 쓸 최신 체결가·호가가 아직 없습니다.'),code);continue
            if time.monotonic()-quote[3]>5:
                self.note_entry(explanation('STALE_QUOTE','최신 시세가 오래되어 대기','최근 시세가 5초를 초과하여 오래된 가격으로 주문하지 않습니다.',ageSeconds=round(time.monotonic()-quote[3],1)),code);continue
            price=max(quote[0]+tick(quote[0]),quote[1]);p0=self.signals.p0[code]
            price=(price/tick(price)).to_integral_value(rounding='ROUND_CEILING')*tick(price)
            if price<=p0/2:
                self.note_entry(explanation('PRICE_BELOW_HALF','주문가격이 P0 절반 이하',f'주문가격 {price}가 P0 {p0}의 절반 {p0/2} 이하라 매수 대상에서 제외합니다.',category='excluded',price=str(price),p0=str(p0)),code);continue
            previous=[bar for m,bar in self.signals.bars[code].items() if m<minute]
            if not previous:
                self.note_entry(explanation('NO_VOLUME_BAR','수량 기준이 될 확정 분봉 없음','거래량 10% 수량 제한에 사용할 직전 실제 분봉이 없습니다.'),code);continue
            if self.available_cash is None:
                self.note_entry(explanation('CASH_NOT_CONFIRMED','주문가능 현금 확인 대기','증권사 잔고 조회에서 주문가능 현금을 아직 확인하지 못했습니다.'),code);continue
            volume=max(previous,key=lambda bar:bar.minute).volume
            remaining=Decimal(self.settings.daily_budget)-self.ledger.budget_used(day)
            budget=min(remaining,self.available_cash)
            qty=min(int(budget//(price*250000+500)),volume//10)
            if qty>0:await self.submit(f'{day}:{code}:BUY:{minute}',code,'BUY',qty,price,p0,self.signals.plans[code]['branch'])
            elif remaining<=0:
                self.note_entry(explanation('DAILY_BUDGET_USED','하루 공유 매수 예산 소진','하루 500만원 한도가 체결 금액·수수료·미체결 주문 예약분으로 소진되었습니다.',remainingBudget=str(remaining)),code)
            elif self.available_cash<=0:
                self.note_entry(explanation('NO_AVAILABLE_CASH','계좌 주문가능 현금 부족','증권사가 확인한 주문가능 현금이 없어 주문하지 않았습니다.'),code)
            elif volume//10==0:
                self.note_entry(explanation('VOLUME_TOO_LOW','거래량이 적어 주문수량 0계약',f'직전 실제 분봉 거래량 {volume}의 10%를 정수로 내리면 0계약입니다.',volume=volume),code)
            else:
                cost=price*250000+500
                self.note_entry(explanation('LESS_THAN_ONE_CONTRACT','남은 자금으로 1계약을 살 수 없음',f'사용 가능한 금액 {budget:,.0f}원보다 1계약 원금·수수료 {cost:,.0f}원이 큽니다.',availableBudget=str(budget),oneContractCost=str(cost)),code)

    @staticmethod
    def cancel_label(cause):
        return {'SERVER_STOP':'백엔드 종료','ENTRY_TIME_ENDED':'11:00 신규매수 시간 종료',
                'OWN_HALVED':'본인 반토막','RECOVERY_HOLD':'연결·분봉 복구 대기','ORDER_TTL':'30초 미체결 시간 초과'}.get(cause,'주문 취소')

    async def cancel_order(self,order,now,cause=None):
        if order['day']!=now.strftime('%Y%m%d'):
            self.halted=True;self.halt_detail='이전 날짜 미종결 주문'
            self.event('OLD_ORDER_REVIEW',order['code']+' · 이전 날짜 주문은 조회로 확인하며 오늘 주문번호로 취소하지 않습니다.')
            return
        key='cancel:'+order['client_id'];previous=self.ledger.meta(key)
        rejected=(previous or {}).get('rejected',0)
        # A rejected cancel usually means the order already filled or closed; the reconciliation
        # it triggers settles that, so retries slow down instead of repeating every 5 seconds.
        hold=min(120,5*2**max(0,rejected-1)) if rejected else 5
        if previous and (now-datetime.fromisoformat(previous['sentAt'])).total_seconds()<hold:return
        self.ledger.state(order['client_id'],'CANCEL_PENDING')
        self.ledger.set_meta(key,{'sentAt':now.isoformat(),'cause':cause,'rejected':rejected})
        if order['side']=='BUY':self.note_entry(explanation('CANCEL_REQUESTED','미체결 잔량 취소 요청',self.cancel_label(cause)+'에 따라 잔여 매수 주문의 취소를 요청합니다. 취소 확정은 아직 대기 중입니다.',category='unfilled'),order['code'])
        try:await self.broker.cancel(order['broker_id'])
        except OrderUncertain:pass
        except BrokerError as error:
            self.ledger.state(order['client_id'],'PARTIAL' if order['filled']>0 else 'ACCEPTED')
            self.ledger.set_meta(key,{'sentAt':now.isoformat(),'cause':cause,'rejected':rejected+1})
            self.event('CANCEL_REJECTED',f'{order["code"]} {order["side"]} · 취소 거절 {error.code} · HTTP {error.status} · 체결·종결 여부를 주문 조회로 확인')
        self.last_reconcile=0

    def order_recovering(self,code):
        """Live data for this order is unproven: full recovery, a quote outage, or a repair of the code or its pair."""
        if self.recovery_needed or self.stream_state!='connected':return True
        related={code}
        plan=self.signals.plans.get(code) if self.signals else None
        if plan and plan.get('pair'):related.add(plan['pair'])
        return bool(related&(set(self.repair_codes)|self.bars.suspect))

    async def cancel_pending_entries(self,now):
        minute=now.hour*100+now.minute
        for order in self.ledger.pending():
            if not order['broker_id'] or order['status']=='CANCEL_PENDING':continue
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(order['created_at']).replace(tzinfo=timezone.utc)).total_seconds()
            quote=self.quotes.get(order['code'])
            half=quote and quote[0]<=Decimal(order['p0'])/2
            recovering=order['side']=='BUY' and self.order_recovering(order['code'])
            if age>30 or (order['side']=='BUY' and (minute>1100 or half or recovering)):
                cause='ENTRY_TIME_ENDED' if minute>1100 else 'OWN_HALVED' if half else 'RECOVERY_HOLD' if recovering else 'ORDER_TTL'
                await self.cancel_order(order,now,cause)

    async def manage_exits(self,now):
        minute=now.hour*100+now.minute;day=now.strftime('%Y%m%d')
        if not 900<=minute<=1519:return
        for lot in self.ledger.active_lots():
            pending=self.ledger.pending()
            quote=self.quotes.get(lot['code'])
            closing=minute==1519
            recovered=self.ledger.exit_request(lot['id'])
            fresh=quote and time.monotonic()-quote[3]<=5
            if not closing and not recovered and not fresh:continue
            price=quote[0] if fresh else Decimal(0)
            stop=Decimal(lot['stop']) if lot['stop'] is not None else None
            target=Decimal(lot['target'])
            reason='SESSION_CLOSE' if closing else recovered['reason'] if recovered else 'STOP' if stop is not None and price<=stop else 'TARGET' if price>=target+tick(target) else ''
            if reason in ('STOP','RECOVERED_STOP','SESSION_CLOSE'):
                self.ledger.request_exit(lot['id'],day,minute,reason)
            existing=next((p for p in pending if p['side']=='SELL' and p['lot_id']==lot['id']),None)
            if existing:
                if reason in ('STOP','RECOVERED_STOP','SESSION_CLOSE') and existing['reason']=='TARGET' and existing['status']!='CANCEL_PENDING':
                    await self.cancel_order(existing,now)
                continue
            if reason:
                attempt=self.ledger.db.execute("SELECT COUNT(*) FROM orders WHERE lot_id=? AND side='SELL'",(lot['id'],)).fetchone()[0]
                await self.submit(f'{day}:lot{lot["id"]}:SELL:{minute}:{attempt}',lot['code'],'SELL',lot['remaining'],target,
                                  Decimal(lot['p0']),reason,lot['id'],market=reason!='TARGET')
            if fresh and self.data_ready:self.ledger.set_meta('monitored:'+str(lot['id']),now.isoformat())
