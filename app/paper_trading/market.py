"""Actual KIS tick/minute records and verified weekly option master metadata."""
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

KST = ZoneInfo('Asia/Seoul')


@dataclass(frozen=True)
class Candle:
    date: str
    minute: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    complete: bool = True

    def valid(self):
        prices=(self.open,self.high,self.low,self.close)
        return (self.complete and 900 <= self.minute <= 1519 and self.volume>0 and all(x.is_finite() and x>0 for x in prices)
                and self.low<=min(prices) and self.high>=max(prices))


@dataclass(frozen=True)
class Instrument:
    code: str
    isin: str
    side: str
    group: str
    expiry: str
    name: str
    atm: bool = False


async def weekly_master(broker):
    async with httpx.AsyncClient(timeout=20,follow_redirects=False) as client:
        response=await client.get('https://new.real.download.dws.co.kr/common/master/fo_idx_code_mts.mst.zip')
        response.raise_for_status()
    # Read the named member directly; never extract a remote archive to disk.
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        text=archive.read('fo_idx_code_mts.mst').decode('cp949')
    rows=[row.split('|') for row in text.splitlines()]
    references=[row[1].strip() for row in rows if len(row)>=9 and row[0].strip()=='1' and row[7].strip()=='2001']
    if references:broker.calendar_code=references[0]
    selected=[row for row in rows if len(row)>=9 and row[0].strip() in ('L','M')]
    expiries={}
    instruments=[]
    for row in selected:
        code=row[1].strip();group=code[1:6]
        if not re.fullmatch(r'[A-Z0-9]{9}',code): continue
        if group not in expiries:
            quote=await broker.quote(code)
            expiry=(quote.get('output1') or {}).get('futs_last_tr_date','')
            if not re.fullmatch(r'\d{8}',expiry): raise ValueError('정확한 만기일을 확인하지 못했습니다.')
            expiries[group]=expiry
        instruments.append(Instrument(code,row[2].strip(),'CALL' if row[0].strip()=='L' else 'PUT',group,expiries[group],row[3].strip(),row[4].strip()=='1'))
    return instruments


def parse_candle(row):
    try:
        candle=Candle(str(row['stck_bsop_date']),int(str(row['stck_cntg_hour'])[:4]),
                      *(Decimal(str(row[key])) for key in ('futs_oprc','futs_hgpr','futs_lwpr','futs_prpr')),
                      int(row['cntg_vol']))
    except (KeyError,ValueError,ArithmeticError): return None
    return candle if candle.valid() else None


@dataclass(frozen=True)
class HistoryBatch:
    candles: list
    complete: bool
    cursor: str | None
    reason: str = ''


class HistoryError(ValueError):
    pass


def row_stamp(row):
    day=str(row.get('stck_bsop_date',''));hour=str(row.get('stck_cntg_hour',''))
    if not re.fullmatch(r'\d{8}',day) or not re.fullmatch(r'\d{6}',hour):return None
    if int(hour[:2])>23 or int(hour[2:4])>59:return None
    return day,int(hour[:4])


async def history_batch(broker,code,day,now,past=True,*,cursor=None,stop_after=None,on_page=None,on_raw_page=None,max_pages=12):
    """Page one exact date. Empty/older rows are boundaries, never replacement candles."""
    hour=cursor or now.strftime('%H%M%S');seen=set();result={}
    for _ in range(max_pages):
        rows=await broker.minute_bars(code,day,hour,'Y' if past else 'N')
        if not rows:
            if on_page:on_page([],None,True)
            return HistoryBatch(list(result.values()),True,None)
        stamps=[stamp for row in rows if (stamp:=row_stamp(row))]
        if not stamps:raise HistoryError('MINUTE_DATE_SCHEMA')
        candles=[]
        for row in rows:
            stamp=row_stamp(row)
            if not stamp or stamp[0]!=day or not 900<=stamp[1]<=1519 or stamp[1]>=int(now.strftime('%H%M')):continue
            candle=parse_candle(row)
            if int(row.get('cntg_vol') or 0)>0 and candle is None:raise HistoryError('MINUTE_OHLC_INVALID')
            if candle and (stop_after is None or candle.minute>stop_after):candles.append(candle)
        for candle in candles:
            result[(candle.date,candle.minute)]=candle
        if on_raw_page:on_raw_page(rows)
        oldest=min(stamps)
        if oldest[0]>day:raise HistoryError('MINUTE_WRONG_DATE')
        complete=oldest[0]<day or oldest[1]<=900 or (stop_after is not None and oldest[1]<=stop_after)
        if complete:
            if on_page:on_page(candles,None,True)
            return HistoryBatch(sorted(result.values(),key=lambda c:c.minute),True,None)
        if oldest in seen:
            if on_page:on_page(candles,hour,False)
            return HistoryBatch(list(result.values()),False,hour,'PAGINATION_STALLED')
        seen.add(oldest)
        total=oldest[1]//100*60+oldest[1]%100-1
        hour=f'{total//60:02d}{total%60:02d}59'
        if on_page:on_page(candles,hour,False)
    return HistoryBatch(list(result.values()),False,hour,'PAGE_LIMIT')


async def history(broker,code,day,now,past=True):
    result=await history_batch(broker,code,day,now,past)
    if not result.complete:raise HistoryError(result.reason)
    return result.candles


def incomplete(candle):
    return Candle(candle.date,candle.minute,candle.open,candle.high,candle.low,candle.close,candle.volume,False)


class TickBars:
    """Minute candles from live trades, verified by the provider's cumulative volume.

    A minute is complete only if every trade in it was seen: each tick must satisfy
    previous cumulative + tick volume == cumulative. Breaks are reported per code in
    `repair`. After a disconnect, codes stay `suspect` (their open candle is held) until
    the first tick proves continuity, or the caller resolves them by REST.
    """
    GRACE_SECONDS=2

    def __init__(self):
        self.current={};self.last_time={};self.first_minute={};self.needs_repair=False
        self.repair=set();self.finalized={};self.suspect=set()

    def _broken(self,code):
        self.needs_repair=True;self.repair.add(code)

    def push(self,code,when:datetime,price:Decimal,volume:int,cumulative:int):
        if when.tzinfo is None:raise ValueError('timezone required')
        minute=when.hour*100+when.minute
        if volume<=0 or not price.is_finite() or price<=0:return None
        day=when.strftime('%Y%m%d');stamp=(day,when.strftime('%H%M%S'),cumulative)
        if code in self.last_time and stamp<=self.last_time[code]:return None
        previous=self.last_time.get(code)
        gap=previous is not None and previous[0]==day and cumulative-previous[2]!=volume
        self.last_time[code]=stamp
        # The first tick after an outage settles whether trades were missed meanwhile.
        self.suspect.discard(code)
        if gap:self._broken(code)
        # Pre-open trades only extend the cumulative-volume chain; they never form candles.
        if not 900<=minute<=1519:return None
        if self.finalized.get(code,('',0))>=(day,minute):
            # A trade for a minute that was already closed: that candle missed it.
            self._broken(code);return None
        if code not in self.first_minute or self.first_minute[code][0]!=day:self.first_minute[code]=(day,minute)
        old=self.current.get(code)
        if gap and old:old=incomplete(old)
        complete=old if old and (old.date,old.minute)<(day,minute) else None
        if complete:self.finalized[code]=(complete.date,complete.minute)
        if not old or (old.date,old.minute)!=(day,minute):
            self.current[code]=Candle(day,minute,price,price,price,price,volume,self.first_minute[code]<(day,minute) and not gap)
        else:self.current[code]=Candle(day,minute,old.open,max(old.high,price),min(old.low,price),price,old.volume+volume,old.complete)
        return complete

    def flush(self,now,grace=None):
        # Trades stamped just before a minute boundary can arrive slightly after it.
        cutoff=now-timedelta(seconds=self.GRACE_SECONDS if grace is None else grace)
        key=(cutoff.strftime('%Y%m%d'),cutoff.hour*100+cutoff.minute)
        done=[(code,candle) for code,candle in self.current.items()
              if (candle.date,candle.minute)<key and code not in self.suspect]
        for code,candle in done:
            del self.current[code];self.finalized[code]=(candle.date,candle.minute)
        return done

    def mark_outage(self):
        self.suspect=set(self.last_time)|set(self.current)

    def resolve(self,code):
        """Give up on tick continuity for `code`; the caller repairs it from REST."""
        self.suspect.discard(code);self.last_time.pop(code,None)
        if code in self.current:self.current[code]=incomplete(self.current[code])

    def drop(self,code):
        for store in (self.current,self.last_time,self.first_minute,self.finalized):store.pop(code,None)
        self.suspect.discard(code);self.repair.discard(code)

    def take_repairs(self):
        codes=set(self.repair);self.repair.clear();self.needs_repair=False
        return codes
