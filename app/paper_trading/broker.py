"""KIS sandbox-only REST adapter; no production credentials or endpoints."""
import asyncio
import hashlib
import heapq
import json
import re
import time
from collections import deque
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path

import httpx

from .config import PAPER_REST, PaperCredentials


class BrokerError(RuntimeError):
    def __init__(self, code='NETWORK', status=0):
        self.code = re.sub(r'[^A-Za-z0-9_-]', '', str(code))[:40] or 'ERROR'
        self.status = status
        super().__init__(f'모의 API 오류 ({self.code}, HTTP {status})')


class OrderUncertain(BrokerError):
    """A mutation might have reached KIS. Never retry it automatically."""


# Lower value goes first when several requests wait for the shared REST slot.
PRIORITY_ORDER, PRIORITY_ACCOUNT, PRIORITY_AUTH, PRIORITY_DATA = 0, 1, 2, 3
APPROVAL_REUSE_SECONDS = 12*3600
# The one read-only quotation outside futures/options: KOSPI200 daily close for expiry settlement.
INDEX_DAILY_PATH = '/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice'


class RateGate:
    """One REST request at a time. Waiters are served by priority, then arrival order."""
    def __init__(self):
        self.busy=False;self.waiters=[];self.sequence=0

    def waiting(self):return sum(1 for *_,future in self.waiters if not future.done())

    async def acquire(self,priority):
        if not self.busy and not self.waiters:
            self.busy=True;return
        future=asyncio.get_running_loop().create_future()
        heapq.heappush(self.waiters,(priority,self.sequence,future));self.sequence+=1
        try:await future
        except asyncio.CancelledError:
            # The slot may already have been handed over just before cancellation.
            if future.done() and not future.cancelled():self.release()
            raise

    def release(self):
        while self.waiters:
            _,_,future=heapq.heappop(self.waiters)
            if not future.done():
                future.set_result(None);return
        self.busy=False


class PaperBroker:
    def __init__(self, credentials: PaperCredentials, runtime: Path, transport=None):
        self.credentials = credentials
        self.runtime = runtime
        self.http = httpx.AsyncClient(base_url=PAPER_REST, timeout=httpx.Timeout(12, connect=6),
                                      follow_redirects=False, transport=transport)
        self.token = ''
        self.expires_at = 0.0
        self.auth_lock = asyncio.Lock()
        self.gate = RateGate()
        self.last_call = 0.0
        self.fingerprint = hashlib.sha256(credentials.appkey.encode()).hexdigest()
        self.request_times=deque(maxlen=1000);self.request_total=0;self.rate_limit_count=0
        self.last_rate_limit=None;self.last_error=None;self.on_rate_limit=None
        self.approval_key='';self.approval_at=0.0;self.approval_requests=0

    def request_stats(self):
        return {'scope':'current_worker','requestsLast60s':sum(t>time.monotonic()-60 for t in self.request_times),
                'totalRequests':self.request_total,'minimumIntervalSeconds':1.2,'rateLimitResponses':self.rate_limit_count,
                'lastRateLimitAt':self.last_rate_limit,'lastError':self.last_error,'waiting':self.gate.waiting(),
                'approvalRequests':self.approval_requests}

    def note_error(self,code,status=0):
        now=datetime.now(timezone.utc).isoformat()
        self.last_error={'code':code,'httpStatus':status,'at':now}
        if code=='EGW00201' or status==429:
            self.rate_limit_count+=1;self.last_rate_limit=now
            if self.on_rate_limit:self.on_rate_limit(code,status)

    async def close(self): await self.http.aclose()

    async def _http(self, method, path, *, data=None, params=None, headers=None, mutation=False, priority=PRIORITY_DATA):
        if not path.startswith('/') or path.startswith('//') or '://' in path:
            raise BrokerError('SANDBOX_ONLY')
        request = self.http.build_request(method, path, json=data, params=params, headers=headers)
        if request.url.host != 'openapivts.koreainvestment.com' or request.url.port != 29443:
            raise BrokerError('SANDBOX_ONLY')
        await self.gate.acquire(PRIORITY_ORDER if mutation else priority)
        try:
            delay = 1.2-(time.monotonic()-self.last_call)
            if delay > 0: await asyncio.sleep(delay)
            self.last_call = time.monotonic()
            self.request_times.append(self.last_call);self.request_total+=1
            try: response = await self.http.send(request)
            except httpx.HTTPError:
                self.note_error('TRANSPORT')
                raise (OrderUncertain if mutation else BrokerError)('TRANSPORT') from None
        finally:
            self.gate.release()
        try: body = response.json()
        except ValueError:
            self.note_error('INVALID_RESPONSE',response.status_code)
            raise (OrderUncertain if mutation else BrokerError)('INVALID_RESPONSE', response.status_code) from None
        if response.status_code >= 500 and mutation:
            self.note_error('SERVER',response.status_code);raise OrderUncertain('SERVER', response.status_code)
        if not response.is_success or str(body.get('rt_cd', '0')) != '0' or 'error_code' in body:
            error=BrokerError(body.get('msg_cd') or body.get('error_code') or 'REJECTED', response.status_code)
            self.note_error(error.code,error.status)
            raise error
        return body, response.headers

    async def authenticate(self):
        async with self.auth_lock:
            if self.token and self.expires_at > time.time()+60: return
            path = self.runtime/'token.json'
            if path.exists():
                try:
                    saved = json.loads(path.read_text(encoding='utf-8'))
                    if saved.get('fingerprint') == self.fingerprint and saved['expires_at'] > time.time()+60:
                        self.token, self.expires_at = saved['token'], saved['expires_at']; return
                except (OSError, ValueError, KeyError, TypeError): pass
            body, _ = await self._http('POST','/oauth2/tokenP',data={'grant_type':'client_credentials',
                          'appkey':self.credentials.appkey,'appsecret':self.credentials.appsecret},priority=PRIORITY_AUTH)
            if not body.get('access_token'): raise BrokerError('NO_TOKEN')
            self.token = body['access_token']
            self.expires_at = time.time()+int(body.get('expires_in', 86400))
            self.runtime.mkdir(parents=True,exist_ok=True)
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps({'fingerprint':self.fingerprint,'token':self.token,'expires_at':self.expires_at}),encoding='utf-8')
            try: tmp.chmod(0o600)
            except OSError: pass
            tmp.replace(path)

    async def approval(self):
        # Reconnects after a server-side close reuse the key; a rejected handshake discards it.
        if self.approval_key and time.monotonic()-self.approval_at<APPROVAL_REUSE_SECONDS:return self.approval_key
        self.approval_requests+=1
        body, _ = await self._http('POST','/oauth2/Approval',data={'grant_type':'client_credentials',
                      'appkey':self.credentials.appkey,'secretkey':self.credentials.appsecret},priority=PRIORITY_AUTH)
        if not body.get('approval_key'): raise BrokerError('NO_APPROVAL')
        self.approval_key,self.approval_at=body['approval_key'],time.monotonic()
        return self.approval_key

    def invalidate_approval(self):self.approval_key='';self.approval_at=0.0

    async def call(self, path, tr_id, params=None, data=None, continuation=''):
        await self.authenticate()
        if not (tr_id.startswith('V') or path.startswith('/uapi/domestic-futureoption/v1/quotations/') or
                (path==INDEX_DAILY_PATH and data is None)):
            raise BrokerError('PAPER_TR_ONLY')
        headers={'authorization':f'Bearer {self.token}','appkey':self.credentials.appkey,
                 'appsecret':self.credentials.appsecret,'tr_id':tr_id,'custtype':'P'}
        if continuation: headers['tr_cont']=continuation
        priority=PRIORITY_ACCOUNT if '/trading/' in path else PRIORITY_DATA
        for attempt in range(3):
            try:
                return await self._http('POST' if data is not None else 'GET',path,params=params,data=data,headers=headers,
                                        mutation=data is not None,priority=priority)
            except BrokerError as error:
                if data is not None or attempt==2:raise
                if error.status==401 or error.code in ('EGW00121','EGW00123'):
                    self.token='';self.expires_at=0
                    cache=self.runtime/'token.json'
                    if cache.exists():cache.unlink()
                    await self.authenticate();headers['authorization']=f'Bearer {self.token}'
                    continue
                if error.code not in ('EGW00201','TRANSPORT') and error.status<500:raise
                await asyncio.sleep(1.5*(attempt+1))

    def account(self):
        if not self.credentials.cano: raise BrokerError('ACCOUNT_REQUIRED')
        return {'CANO':self.credentials.cano,'ACNT_PRDT_CD':self.credentials.product}

    async def _pages(self, path, tr, params):
        rows, seen, continuation = [], set(), ''
        for _ in range(100):
            body, headers = await self.call(path,tr,params=params,continuation=continuation)
            rows.extend(body.get('output1') or [])
            if headers.get('tr_cont') not in ('F','M'): return rows, body.get('output2') or {}
            keys = (body.get('ctx_area_fk200',''),body.get('ctx_area_nk200',''))
            if keys in seen: raise BrokerError('PAGINATION_STALLED')
            seen.add(keys);params.update(CTX_AREA_FK200=keys[0],CTX_AREA_NK200=keys[1]);continuation='N'
        raise BrokerError('PAGINATION_LIMIT')

    async def balance(self):
        return await self._pages('/uapi/domestic-futureoption/v1/trading/inquire-balance','VTFO6118R',
                    {**self.account(),'MGNA_DVSN':'01','EXCC_STAT_CD':'1','CTX_AREA_FK200':'','CTX_AREA_NK200':''})

    async def orders(self, day):
        return await self._pages('/uapi/domestic-futureoption/v1/trading/inquire-ccnl','VTTO5201R',
                    {**self.account(),'STRT_ORD_DT':day,'END_ORD_DT':day,'SLL_BUY_DVSN_CD':'00',
                     'CCLD_NCCS_DVSN':'00','SORT_SQN':'AS','PDNO':'','STRT_ODNO':'','MKET_ID_CD':'',
                     'CTX_AREA_FK200':'','CTX_AREA_NK200':''})

    async def quote(self, code):
        body, _ = await self.call('/uapi/domestic-futureoption/v1/quotations/inquire-price','FHMIF10000000',
                     params={'FID_COND_MRKT_DIV_CODE':'O','FID_INPUT_ISCD':code})
        return body

    async def minute_bars(self, code, day, hour='151900', past='N'):
        body, _ = await self.call('/uapi/domestic-futureoption/v1/quotations/inquire-time-fuopchartprice','FHKIF03020200',
                  params={'FID_COND_MRKT_DIV_CODE':'O','FID_INPUT_ISCD':code,'FID_HOUR_CLS_CODE':'60',
                          'FID_PW_DATA_INCU_YN':past,'FID_FAKE_TICK_INCU_YN':'N','FID_INPUT_DATE_1':day,'FID_INPUT_HOUR_1':hour})
        return body.get('output2') or []

    async def trading_days(self,code,start,end):
        body,_=await self.call('/uapi/domestic-futureoption/v1/quotations/inquire-daily-fuopchartprice','FHKIF03020100',
                    params={'FID_COND_MRKT_DIV_CODE':'F','FID_INPUT_ISCD':code,'FID_INPUT_DATE_1':start,
                            'FID_INPUT_DATE_2':end,'FID_PERIOD_DIV_CODE':'D'})
        return sorted({str(row['stck_bsop_date']) for row in body.get('output2') or []
                       if re.fullmatch(r'\d{8}',str(row.get('stck_bsop_date',''))) and int(row.get('acml_vol') or 0)>0})

    async def daily_bar(self,code,day):
        body,_=await self.call('/uapi/domestic-futureoption/v1/quotations/inquire-daily-fuopchartprice','FHKIF03020100',
                    params={'FID_COND_MRKT_DIV_CODE':'O','FID_INPUT_ISCD':code,'FID_INPUT_DATE_1':day,
                            'FID_INPUT_DATE_2':day,'FID_PERIOD_DIV_CODE':'D'})
        return next((r for r in body.get('output2') or [] if str(r.get('stck_bsop_date'))==day),None)

    async def index_close(self,day,code='2001'):
        """KOSPI200(2001) closing index of `day`, or None when that date has no row yet."""
        body,_=await self.call(INDEX_DAILY_PATH,'FHKUP03500100',
                    params={'FID_COND_MRKT_DIV_CODE':'U','FID_INPUT_ISCD':code,'FID_INPUT_DATE_1':day,
                            'FID_INPUT_DATE_2':day,'FID_PERIOD_DIV_CODE':'D'})
        row=next((r for r in body.get('output2') or [] if str(r.get('stck_bsop_date'))==day),None)
        try:value=Decimal(str((row or {}).get('bstp_nmix_prpr') or ''))
        except ArithmeticError:return None
        return value if value.is_finite() and value>0 else None

    async def order(self, code, side, quantity, price, market=False):
        if side not in ('BUY','SELL') or quantity <= 0 or not re.fullmatch(r'[A-Z0-9]{9}',code):
            raise BrokerError('INVALID_ORDER')
        value=Decimal(str(price))
        if not value.is_finite() or (not market and value<=0) or (market and side!='SELL'): raise BrokerError('INVALID_PRICE')
        body, _ = await self.call('/uapi/domestic-futureoption/v1/trading/order','VTTO1101U',data={**self.account(),
                'ORD_PRCS_DVSN_CD':'02','SLL_BUY_DVSN_CD':'02' if side=='BUY' else '01','SHTN_PDNO':code,
                'ORD_QTY':str(quantity),'UNIT_PRICE':'0' if market else str(value),'NMPR_TYPE_CD':'02' if market else '01','KRX_NMPR_CNDT_CD':'0',
                'ORD_DVSN_CD':'02' if market else '01','CTAC_TLNO':'','FUOP_ITEM_DVSN_CD':''})
        output=body.get('output') or {}
        number=output.get('ODNO') or output.get('odno')
        if not number: raise OrderUncertain('NO_ORDER_NUMBER')
        return str(number)

    async def cancel(self, number):
        body, _ = await self.call('/uapi/domestic-futureoption/v1/trading/order-rvsecncl','VTTO1103U',data={**self.account(),
                'ORD_PRCS_DVSN_CD':'02','RVSE_CNCL_DVSN_CD':'02','ORGN_ODNO':str(number),'ORD_QTY':'0',
                'UNIT_PRICE':'0','NMPR_TYPE_CD':'01','KRX_NMPR_CNDT_CD':'0','RMN_QTY_YN':'Y','ORD_DVSN_CD':'01',
                'FUOP_ITEM_DVSN_CD':''})
        return body
