"""Sandbox WebSocket with bounded subscriptions, AES notices and reconnect.

Subscription changes are sent on the live connection (register/unregister) instead of
reconnecting: KIS refused new handshakes for minutes after a client-side teardown.

A connection can also stay open while delivering nothing (2026-11-26 10:21:48 onward, no
trades and no hourly server close). During market hours, once trades have flowed today,
a silence longer than `idle_seconds` closes the connection and reconnects.
"""
import asyncio
import base64
import json
import time
from datetime import datetime
from decimal import Decimal

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import websockets

from .config import PAPER_WS
from .broker import BrokerError
from .market import KST

PRICE_TR='H0IOCNT0'
NOTICE_TRS=('H0IFCNI9','H0IFCNI0')
MAX_PRICE_CODES=39


class StreamError(ValueError):
    pass


def decrypt_notice(payload,key,iv):
    decryptor=Cipher(algorithms.AES(key.encode()),modes.CBC(iv.encode())).decryptor()
    plain=decryptor.update(base64.b64decode(payload))+decryptor.finalize()
    unpad=padding.PKCS7(128).unpadder()
    return (unpad.update(plain)+unpad.finalize()).decode('utf-8')


def failure_detail(error):
    if isinstance(error,BrokerError):return error.code
    if isinstance(error,StreamError):return str(error)
    response=getattr(error,'response',None)
    status=getattr(response,'status_code',None)
    # Handshake rejections keep the HTTP status but never the response body.
    return f'{type(error).__name__}:{status}' if status else type(error).__name__


def market_hours(now):
    return now.weekday()<5 and 900<=now.hour*100+now.minute<1520


class PaperStream:
    def __init__(self,broker,on_tick,on_notice,on_state,idle_seconds=30.0):
        self.broker=broker;self.on_tick=on_tick;self.on_notice=on_notice;self.on_state=on_state
        self.desired=[];self.active=set();self.changed=asyncio.Event()
        self.connections=0
        self.idle_seconds=idle_seconds;self.idle_strikes=0;self.price_day=None
        self.clock=lambda:datetime.now(KST)

    def idle_expired(self,last_price):
        """True when trades stopped arriving mid-session. Holidays (no trade today) never trip it;
        repeated silences without a trade in between double the limit (market halts)."""
        now=self.clock()
        if not self.active or self.price_day!=now.strftime('%Y%m%d') or not market_hours(now):return False
        return time.monotonic()-last_price>self.idle_seconds*2**min(self.idle_strikes,4)

    def update(self,codes):
        codes=sorted(set(codes))
        if len(codes)>MAX_PRICE_CODES:raise ValueError('시세 39종목과 체결통보 1건을 초과하는 구독은 허용하지 않습니다.')
        self.desired=codes;self.changed.set()

    async def send(self,ws,approval,action,tr,key):
        await ws.send(json.dumps({'header':{'approval_key':approval,'custtype':'P','tr_type':action,'content-type':'utf-8'},
                                  'body':{'input':{'tr_id':tr,'tr_key':key}}}))
        await asyncio.sleep(.1)

    async def sync(self,ws,approval,pending):
        wanted=set(self.desired)
        # Unregister first so the connection never exceeds the subscription limit.
        for code in sorted(self.active-wanted):
            self.active.discard(code);pending[(PRICE_TR,code)]='2'
            await self.send(ws,approval,'2',PRICE_TR,code)
        for code in sorted(wanted-self.active):
            self.active.add(code);pending[(PRICE_TR,code)]='1'
            await self.send(ws,approval,'1',PRICE_TR,code)

    async def run(self,codes,stop):
        if len(codes)>MAX_PRICE_CODES:raise ValueError('시세 39종목과 체결통보 1건을 초과하는 구독은 허용하지 않습니다.')
        if not self.changed.is_set():self.desired=sorted(set(codes))
        attempt=0
        while not stop.is_set():
            try:
                approval=await self.broker.approval();aes={}
                async with websockets.connect(PAPER_WS,ping_interval=None,open_timeout=10,close_timeout=5,proxy=None,max_queue=4096) as ws:
                    self.connections+=1;self.active=set();pending={};ready=False
                    self.on_state('connecting')
                    if self.broker.credentials.htsid:
                        pending[(NOTICE_TRS[0],self.broker.credentials.htsid)]='1'
                        await self.send(ws,approval,'1',NOTICE_TRS[0],self.broker.credentials.htsid)
                    self.changed.clear();await self.sync(ws,approval,pending)
                    if not pending:ready=True;self.on_state('connected')
                    attempt=0;last_price=time.monotonic()
                    while not stop.is_set():
                        if self.idle_expired(last_price):
                            self.idle_strikes+=1;raise StreamError('NO_DATA')
                        if self.changed.is_set():
                            self.changed.clear();await self.sync(ws,approval,pending)
                        try:frame=await asyncio.wait_for(ws.recv(),.5)
                        except asyncio.TimeoutError:continue
                        if isinstance(frame,bytes):frame=frame.decode('utf-8')
                        if frame.startswith('{'):
                            message=json.loads(frame);header=message.get('header') or {};body=message.get('body') or {}
                            tr=header.get('tr_id')
                            if tr=='PINGPONG':await ws.pong(frame.encode());continue
                            identity=(tr,header.get('tr_key',''))
                            text=str(body.get('msg1') or '').upper()
                            action='2' if 'UNSUB' in text else '1'
                            if identity not in pending and not header.get('tr_key'):
                                matching=[item for item,kind in pending.items() if item[0]==tr and kind==action] or \
                                         [item for item in pending if item[0]==tr]
                                if len(matching)==1:identity=matching[0]
                            requested=pending.pop(identity,None)
                            if body.get('rt_cd') not in (None,'0') and 'ALREADY' not in text and requested!='2':
                                code=''.join(c for c in str(body.get('msg_cd') or 'SUBSCRIPTION_REJECTED') if c.isalnum() or c=='_')[:40]
                                raise StreamError(code)
                            output=body.get('output') or {}
                            if output.get('key') and output.get('iv'):aes[tr]=(output['key'],output['iv'])
                            if not ready and not any(kind=='1' for kind in pending.values()):
                                ready=True;self.on_state('connected')
                            self.on_state('subscription_ack');continue
                        parts=frame.split('|',3)
                        if len(parts)!=4:continue
                        encrypted,tr,count,payload=parts
                        if tr==PRICE_TR and encrypted=='0':
                            last_price=time.monotonic();self.idle_strikes=0
                            self.price_day=self.clock().strftime('%Y%m%d')
                            values=payload.split('^');count=int(count)
                            if count<=0 or len(values)%count:raise ValueError('시세 프레임 길이가 맞지 않습니다.')
                            width=len(values)//count
                            if width<44:raise ValueError('시세 필드가 부족합니다.')
                            for i in range(count):
                                row=values[i*width:(i+1)*width]
                                if row[0] not in self.active:continue
                                now=datetime.now(KST);hour=row[1]
                                when=now.replace(hour=int(hour[:2]),minute=int(hour[2:4]),second=int(hour[4:6]),microsecond=0)
                                await self.on_tick(row[0],when,Decimal(row[2]),int(row[9]),int(row[10]),Decimal(row[41]),Decimal(row[42]))
                        elif tr in NOTICE_TRS:
                            if encrypted=='1':
                                if tr not in aes:raise ValueError('체결통보 복호화 키가 없습니다.')
                                payload=decrypt_notice(payload,*aes[tr])
                            # Raw notice (account/customer fields) never leaves this callback.
                            await self.on_notice(payload.split('^'))
            except asyncio.CancelledError:raise
            except Exception as error:
                detail=failure_detail(error)
                # A silent or server-closed socket says nothing about the approval key; handshake failures do.
                if not detail.startswith('ConnectionClosed') and detail!='NO_DATA' and hasattr(self.broker,'invalidate_approval'):
                    self.broker.invalidate_approval()
                self.on_state('error:'+detail)
                self.on_state('disconnected');attempt+=1
                # A server-side close is reconnected almost immediately; repeated failures back off.
                delay=.5 if attempt==1 and detail.startswith('ConnectionClosed') else min(30,2**min(attempt,5))
                try:await asyncio.wait_for(stop.wait(),delay)
                except asyncio.TimeoutError:pass
