"""Read-only connectivity probe. Never sends an order."""
import asyncio
import json
from datetime import datetime

from .broker import PaperBroker, BrokerError
from .config import PaperSettings, PaperCredentials, ConfigError
from .market import KST, weekly_master
from .stream import PaperStream
from .worker import WorkerLock


async def probe():
    settings=PaperSettings.from_env()
    lock=WorkerLock(settings.runtime/'worker.lock')
    if not lock.acquire():return {'mode':'paper','skipped':'모의 작업자가 실행 중입니다. 상태 API에서 확인하세요.'}
    broker=None
    result={'mode':'paper','checkedAt':datetime.now(KST).isoformat(),'ordersSubmitted':0}
    try:
        credentials=PaperCredentials.load(settings.credentials_path)
        broker=PaperBroker(credentials,settings.runtime)
        result.update(accountConfigured=bool(credentials.cano),htsConfigured=bool(credentials.htsid))
        await broker.authenticate();result['tokenIssued']=True
        if credentials.cano:
            positions,_=await broker.balance();result.update(balanceQuerySucceeded=True,positionCount=len(positions))
            orders,_=await broker.orders(datetime.now(KST).strftime('%Y%m%d'))
            result['ordersQuerySucceeded']=True
        instruments=await weekly_master(broker)
        result['weeklyContracts']=len(instruments)
        if instruments:
            active=next((item for item in instruments if item.atm),instruments[len(instruments)//4])
            code=active.code
            bars=await broker.minute_bars(code,datetime.now(KST).strftime('%Y%m%d'))
            result.update(minuteRequestSucceeded=True,minuteRows=len(bars),priceCode=code,actualExpiry=active.expiry)
            state={'subscriptionAcks':0,'priceTicks':0,'fillNotices':0}
            async def tick(*args):state['priceTicks']+=1
            async def notice(*args):state['fillNotices']+=1
            def on_state(value):
                if value=='subscription_ack':state['subscriptionAcks']+=1
                if value=='connected':state['transportConnected']=True
            stop=asyncio.Event()
            task=asyncio.create_task(PaperStream(broker,tick,notice,on_state).run([code],stop))
            try:await asyncio.wait_for(asyncio.shield(task),6)
            except asyncio.TimeoutError:pass
            finally:
                # Close cleanly: an abandoned session made KIS refuse the next handshake for minutes.
                stop.set();await asyncio.wait({task},timeout=6);task.cancel()
                try:await task
                except asyncio.CancelledError:pass
            result['websocket']=state
    except ConfigError as error:result['configurationError']=str(error)
    except BrokerError as error:result.update(errorCode=error.code,httpStatus=error.status)
    except Exception as error:result['errorType']=type(error).__name__
    finally:
        if broker:await broker.close()
        lock.release()
    settings.runtime.mkdir(parents=True,exist_ok=True)
    (settings.runtime/'connection_check.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


if __name__=='__main__':
    try:print(json.dumps(asyncio.run(probe()),ensure_ascii=True))
    except Exception as error:print(json.dumps({'errorType':type(error).__name__}))
