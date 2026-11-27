"""Confirmed fills only. An accepted order is not a trade."""
import json
import sqlite3
from decimal import Decimal


def trade_reason(reason,multiple):
    return {'below_p0':'P0 아래 진입','ma120':'갭보정 MA120 돌파 진입','TARGET':f'{multiple}배 익절',
            'STOP':'가격 손절','RECOVERED_STOP':'중단 구간 손절 확인','SESSION_CLOSE':'정규장 잔여 청산',
            'EXPIRY':'만기 결제(KOSPI200 종가 기준)'}.get(reason,'저장된 전략 주문')


def read_trades(worker,day=None):
    day=day or worker.clock().strftime('%Y%m%d')
    report={'date':day,'availableDates':[],'records':[],'summary':{'buyQuantity':0,'sellQuantity':0,'buyAmount':0,
        'sellAmount':0,'fees':0,'realizedPnl':0},'timeBasis':'체결 확인 시각 · KST'}
    db=worker.ledger.db if worker.ledger else None;owned=False
    try:
        if db is None:
            path=worker.settings.runtime/'ledger.sqlite3'
            if not path.exists():return report
            db=sqlite3.connect('file:'+path.as_posix()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row;owned=True
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        instruments={}
        if 'instruments' in tables:
            instruments={r[0]:json.loads(r[1]) for r in db.execute('SELECT code,context FROM instruments')}
        rows=[]
        if 'fills' in tables:
            report['availableDates']=[r[0] for r in db.execute('SELECT DISTINCT day FROM fills ORDER BY day DESC')]
            rows=[dict(r) for r in db.execute('SELECT * FROM fills WHERE day=? ORDER BY id DESC',(day,))]
        elif 'orders' in tables:
            # Older databases have a confirmed cumulative quantity, but no precise confirmation time.
            report['availableDates']=[r[0] for r in db.execute('SELECT DISTINCT day FROM orders WHERE filled>0 ORDER BY day DESC')]
            for order in db.execute('SELECT * FROM orders WHERE day=? AND filled>0',(day,)):
                order=dict(order);qty=order['filled'];price=Decimal(order['fill_value'])/qty
                gross=price*qty*250000;fee=qty*500;realized=None
                if order['side']=='SELL' and order.get('lot_id') and 'lots' in tables:
                    lot=db.execute('SELECT buy FROM lots WHERE id=?',(order['lot_id'],)).fetchone()
                    if lot:realized=(price-Decimal(lot[0]))*qty*250000-qty*1000
                rows.append({'id':'legacy:'+order['client_id'],'code':order['code'],'side':order['side'],'quantity':qty,
                    'price':str(price),'gross':str(gross),'fee':str(fee),'cashflow':str(-(gross+fee) if order['side']=='BUY' else gross-fee),
                    'realized_pnl':str(realized) if realized is not None else None,'confirmed_at':None,
                    'source':'legacy_cumulative','reason':order.get('reason',''),'multiple':order.get('multiple',2)})
        for row in rows:
            if int(row['quantity'])<=0:continue
            item={'id':row['id'],'date':day,'code':row['code'],'optionType':instruments.get(row['code'],{}).get('side'),
                  'side':row['side'],'quantity':row['quantity'],'price':float(row['price']),'gross':float(row['gross']),
                  'fee':float(row['fee']),'cashflow':float(row['cashflow']),
                  'realizedPnl':float(row['realized_pnl']) if row['realized_pnl'] is not None else None,
                  'confirmedAt':row['confirmed_at'],'source':row['source'],'strategy':f'S1-v0.{row["multiple"]}',
                  'reason':trade_reason(row['reason'],row['multiple'])}
            report['records'].append(item)
            summary=report['summary'];buy=item['side']=='BUY'
            summary['buyQuantity' if buy else 'sellQuantity']+=item['quantity']
            summary['buyAmount' if buy else 'sellAmount']+=item['gross'];summary['fees']+=item['fee']
            if item['realizedPnl'] is not None:summary['realizedPnl']+=item['realizedPnl']
        return report
    except (sqlite3.Error,ValueError,TypeError,KeyError):
        report['readError']='확인된 체결 기록을 읽을 수 없습니다. 주문 접수를 체결로 대체하지 않습니다.'
        return report
    finally:
        if owned:db.close()
