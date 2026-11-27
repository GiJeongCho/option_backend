"""Durable minute recovery with explicit results and an end-of-day reconciliation."""
from datetime import datetime,timedelta
from decimal import Decimal

from .broker import BrokerError
from .market import KST,history_batch,HistoryError,row_stamp


class DataRecovery:
    def __init__(self,broker,ledger,clock=None):
        self.broker=broker;self.ledger=ledger;self.clock=clock or (lambda:datetime.now(KST))

    async def previous_session(self,day):
        key='previous_session:'+day
        cached=self.ledger.meta(key)
        if cached:return cached
        code=getattr(self.broker,'calendar_code',None)
        if not code:raise HistoryError('TRADING_CALENDAR_REFERENCE_REQUIRED')
        date=datetime.strptime(day,'%Y%m%d')
        days=await self.broker.trading_days(code,(date-timedelta(days=45)).strftime('%Y%m%d'),(date-timedelta(days=1)).strftime('%Y%m%d'))
        prior=[d for d in days if d<day]
        if not prior:raise HistoryError('PREVIOUS_TRADING_SESSION_UNCONFIRMED')
        previous=max(prior);self.ledger.set_meta(key,previous)
        return previous

    def retry(self,context,result,seconds):
        context.update(lastResult=result,nextRetryAt=(self.clock()+timedelta(seconds=seconds)).isoformat())

    @staticmethod
    def collect_validation(rows,day,values,preopen_only=False):
        for row in rows:
            stamp=row_stamp(row)
            if not stamp or stamp[0]!=day or not 845<=stamp[1]<=1520:continue
            if preopen_only and not 845<=stamp[1]<900:continue
            try:
                volume=int(row.get('cntg_vol') or 0)
                prices=[Decimal(str(row[k])) for k in ('futs_oprc','futs_hgpr','futs_lwpr','futs_prpr')]
                if volume<=0 or not all(p.is_finite() and p>0 for p in prices):continue
                if prices[2]>min(prices) or prices[1]<max(prices):continue
            except (KeyError,ValueError,ArithmeticError):continue
            values[str(stamp[1])]=[*(str(p) for p in prices),volume]

    def validation_from_cache(self,code,day,context):
        values=dict(context.get('validation',{}))
        for minute,bar in self.ledger.candles(code,day).items():
            values[str(minute)]=[str(bar.open),str(bar.high),str(bar.low),str(bar.close),bar.volume]
        return values

    async def reconcile_daily(self,code,day,context,values):
        daily=await self.broker.daily_bar(code,day)
        context['dailyAuditVersion']=1;context['validation']=values
        if daily is None:
            self.retry(context,'NO_DAILY_REFERENCE',300);return False
        try:
            volume=int(daily['acml_vol'])
            expected=[Decimal(str(daily[k])) for k in ('futs_oprc','futs_hgpr','futs_lwpr','futs_prpr')]
        except (KeyError,ValueError,ArithmeticError):
            self.retry(context,'DAILY_REFERENCE_INVALID',300);return False
        context['dailyVolume']=volume
        if volume==0 and not values:
            context.update(complete=True,cursor=None)
            self.retry(context,'NO_PREVIOUS_TRADES',600);return True

        def matches():
            ordered=[values[key] for key in sorted(values,key=int)]
            total=sum(r[4] for r in ordered);context['fetchedVolume']=total
            if not ordered or total!=volume:return False
            actual=[Decimal(ordered[0][0]),max(Decimal(r[1]) for r in ordered),
                    min(Decimal(r[2]) for r in ordered),Decimal(ordered[-1][3])]
            return actual==expected

        if not matches():
            # The daily bar may include 08:45-08:59. These rows are audit-only.
            before=await self.broker.minute_bars(code,day,'085959','Y')
            self.collect_validation(before,day,values,preopen_only=True)
        if not matches():
            self.retry(context,'DAILY_MISMATCH',300);return False
        context.update(complete=True,cursor=None)
        if self.ledger.candles(code,day):
            context.update(lastResult='DAILY_RECONCILED',nextRetryAt=None)
        else:self.retry(context,'NO_SESSION_TRADES',600)
        return True

    async def ensure(self,code,day,now,force=False,past=False):
        target=now-timedelta(minutes=1)
        through=min(1519,int(target.strftime('%H%M')))
        if through<900:return False
        current=self.ledger.coverage(code,day) or {}
        if not force and current.get('nextRetryAt') and datetime.fromisoformat(current['nextRetryAt'])>self.clock():
            return bool(current.get('complete') and self.ledger.candles(code,day))
        if not force and current.get('complete') and current['through']>=through:return True
        audit=past and hasattr(self.broker,'daily_bar')
        restart_audit=audit and not current.get('dailyAuditVersion') and not current.get('rawBoundsCollected')
        if current and not current.get('complete') and current.get('cursor') and not restart_audit:
            upper=current['through'];cursor=current['cursor'];base=current.get('base')
            asof=datetime.strptime(day+f'{upper:04d}','%Y%m%d%H%M').replace(tzinfo=KST)+timedelta(minutes=1)
            if past:asof=now
        else:
            upper=through;cursor=None
            base=current['through'] if current.get('complete') and not force else None
            asof=now
        context=dict(current)
        context.update(through=upper,base=base,cursor=cursor,checkedAt=self.clock().isoformat())
        values=self.validation_from_cache(code,day,context) if audit else {}

        def raw_page(rows):
            self.collect_validation(rows,day,values)
            context.update(rawBoundsCollected=True,validation=values)

        def checkpoint(candles,next_cursor,complete):
            for candle in candles:self.ledger.save_candle(code,candle)
            context.update(cursor=next_cursor,complete=complete,checkedAt=self.clock().isoformat())
            self.ledger.save_coverage(code,day,context)

        lower=None
        if base is not None:
            lower=int((datetime.strptime(day+f'{base:04d}','%Y%m%d%H%M')-timedelta(minutes=2)).strftime('%H%M'))
        try:
            batch=await history_batch(self.broker,code,day,asof,past=past,cursor=cursor,stop_after=lower,
                                      on_page=checkpoint,on_raw_page=raw_page if audit else None)
            regular=bool(self.ledger.candles(code,day))
            if audit and ((not batch.complete and batch.reason=='PAGINATION_STALLED') or (batch.complete and not regular)):
                complete=await self.reconcile_daily(code,day,context,values)
                context['complete']=complete
            elif not batch.complete:
                complete=False;context['lastResult']=batch.reason
                if batch.reason=='PAGINATION_STALLED':self.retry(context,'PAGINATION_STALLED',300)
            else:
                complete=True;context.update(lastResult='COMPLETE',nextRetryAt=None)
                if past and not regular:self.retry(context,'NO_SESSION_BARS',60)
            self.ledger.save_coverage(code,day,context)
        except BrokerError as error:
            limited=error.code=='EGW00201' or error.status==429
            context.update(complete=False,lastResult='RATE_LIMIT' if limited else 'API_ERROR',apiCode=error.code)
            if past or limited:self.retry(context,context['lastResult'],30)
            self.ledger.save_coverage(code,day,context)
            raise
        if not complete:return False
        if upper<through:return await self.ensure(code,day,now,force=False,past=past)
        return True

    async def previous_minutes(self,code,day,force=False):
        # Include the 15:20 auction in audit metadata, never in strategy candles.
        asof=datetime.strptime(day,'%Y%m%d').replace(tzinfo=KST,hour=15,minute=21)
        cached=self.ledger.coverage(code,day)
        if cached and not force and cached.get('nextRetryAt') and datetime.fromisoformat(cached['nextRetryAt'])>self.clock():
            return bool(cached.get('complete') and self.ledger.candles(code,day))
        if cached and not self.ledger.candles(code,day):
            age=(self.clock()-datetime.fromisoformat(cached['checkedAt'])).total_seconds()
            force=force or age>=60
        ready=await self.ensure(code,day,asof,force,past=True)
        return ready and bool(self.ledger.candles(code,day))

    def detail(self,code,day):
        context=self.ledger.coverage(code,day) or {}
        reason=context.get('lastResult','NOT_CHECKED')
        labels={
            'NOT_CHECKED':'전일 분봉 조회 전','COMPLETE':'조회 완료','DAILY_RECONCILED':'일봉과 거래량·OHLC 대조 완료',
            'PAGINATION_STALLED':'API가 같은 마지막 페이지를 반복 반환','NO_SESSION_BARS':'API 조회 결과 사용 가능한 전일 분봉 없음',
            'NO_PREVIOUS_TRADES':'전일 일봉 거래량 0계약','NO_SESSION_TRADES':'전일 09:00~15:19 실제 거래 분봉 없음',
            'NO_DAILY_REFERENCE':'대조할 전일 일봉을 API에서 제공하지 않음','DAILY_REFERENCE_INVALID':'전일 일봉 형식 확인 필요',
            'DAILY_MISMATCH':'수신 분봉과 전일 일봉의 거래량·OHLC 불일치','RATE_LIMIT':'증권사 요청 한도 응답으로 대기',
            'API_ERROR':'분봉 API 오류 후 재시도 대기','PAGE_LIMIT':'다음 분봉 페이지 이어 받기 대기'}
        return {'code':code,'date':day,'result':reason,'message':labels.get(reason,reason),
                'nextRetryAt':context.get('nextRetryAt'),'regularRows':len(self.ledger.candles(code,day)),
                'dailyVolume':context.get('dailyVolume'),'fetchedVolume':context.get('fetchedVolume'),'apiCode':context.get('apiCode')}
