"""Causal live signals. Decisions use completed candles; orders use current quotes."""
from collections import defaultdict
from decimal import Decimal

from .market import Candle


def tick(price):return Decimal('.01') if price<10 else Decimal('.05')


class MainSignals:
    def __init__(self,instruments,day):
        self.instruments={item.code:item for item in instruments};self.day=day
        self.bars=defaultdict(dict);self.prior={};self.p0={};self.halves={};self.plans={}
        self.blocked='분봉·전일 데이터 준비 중'

    def add(self,code,candle:Candle):
        if code in self.instruments and candle.valid() and candle.date==self.day:self.bars[code][candle.minute]=candle

    def freeze(self):
        self.p0={};self.halves={};self.plans={}
        for code,bars in self.bars.items():
            for minute,bar in sorted(bars.items()):
                if not 900<=minute<=910:continue
                chosen=next((x for x in (bar.open,bar.close,bar.high,bar.low) if Decimal('.4')<=x<=Decimal('1.2')),None)
                if chosen is not None:self.p0[code]=chosen;break
        # Prior coverage is checked before live orders because future MA candidates are not yet known.
        if any(not self.prior.get(code) for code in self.p0):self.blocked='전일 동일 종목 분봉 부족';return
        self.blocked='' if self.p0 else 'P0 적격 종목 없음'

    @staticmethod
    def grid(bars):
        if not bars:return []
        first=min(bars);values=[];last=None
        for total in range(first//100*60+first%100,920):
            minute=total//60*100+total%60
            if minute in bars:last=bars[minute].close
            values.append((minute,last))
        return values

    def cross(self,code,minute):
        current=self.bars[code];previous=self.prior.get(code,{})
        if not previous or minute not in current:return False
        prior=self.grid(previous);ratio=current[min(current)].open/prior[-1][1]
        before=[x[1]*ratio for x in prior]
        values=before+[x[1] for x in self.grid(current) if x[0]<=minute]
        return len(values)>=121 and values[-1]>sum(values[-120:])/120 and values[-2]<=sum(values[-121:-1])/120

    def evaluate(self,minute):
        if self.blocked:return
        for code,p0 in self.p0.items():
            bar=self.bars[code].get(minute)
            if bar and minute>=911 and bar.close<=p0/2:self.halves.setdefault(code,minute)
        for code,p0 in self.p0.items():
            pair=self.pair_for(code)
            if pair is None:continue
            signal=self.halves.get(pair)
            if signal is None or signal>=1100 or (code in self.halves and self.halves[code]<=signal):continue
            decision=self.bars[code].get(signal)
            if decision is None:continue
            plan=self.plans.setdefault(code,{'signal':signal,'pair':pair,'branch':'below_p0' if decision.close<p0 else 'ma120','activation':None})
            if plan['activation'] is None and minute>=signal:
                if plan['branch']=='below_p0':plan['activation']=signal
                elif self.cross(code,minute):plan['activation']=minute

    def pair_for(self,code):
        mine=self.instruments[code];p0=self.p0[code]
        opposite=[other for other in self.p0 if self.instruments[other].side!=mine.side and
                  self.instruments[other].group==mine.group and self.instruments[other].expiry==mine.expiry]
        return min(opposite,key=lambda other:(abs(self.p0[other]-p0),self.p0[other],self.instruments[other].isin.removeprefix('KR4'))) if opposite else None

    def ready(self,minute):
        return sorted((code for code,plan in self.plans.items() if plan['activation'] is not None and
                       plan['activation']<minute<=1100 and (code not in self.halves or minute<=self.halves[code])),
                      key=lambda code:(self.p0[code],self.instruments[code].isin.removeprefix('KR4'),self.plans[code]['pair']))
