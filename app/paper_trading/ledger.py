"""Persistent intentions precede broker calls. Accepted orders are not fills."""
import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from datetime import datetime,timezone


def order_number(value):
    """Canonical KIS order number. Order replies pad with zeros ('0000001256'), order
    inquiries with spaces ('      1256'); both name the same order."""
    return str(value if value is not None else '').strip().lstrip('0')


class Ledger:
    def __init__(self,path:Path):
        path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA busy_timeout=5000')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS orders (
            client_id TEXT PRIMARY KEY, day TEXT, code TEXT, side TEXT, qty INTEGER,
            price TEXT, p0 TEXT, reason TEXT, status TEXT, broker_id TEXT,
            filled INTEGER DEFAULT 0, fill_value TEXT DEFAULT '0', lot_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, multiple INTEGER DEFAULT 2);
          CREATE TABLE IF NOT EXISTS lots (
            id INTEGER PRIMARY KEY, client_id TEXT, code TEXT, day TEXT, qty INTEGER,
            remaining INTEGER, buy TEXT, p0 TEXT, target TEXT, stop TEXT, pnl TEXT DEFAULT '0');
          CREATE TABLE IF NOT EXISTS candles (
            code TEXT, day TEXT, minute INTEGER, op TEXT, hi TEXT, lo TEXT, cl TEXT, vol INTEGER,
            PRIMARY KEY(code,day,minute));
          CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY,value TEXT);
          CREATE TABLE IF NOT EXISTS signals (day TEXT,code TEXT,context TEXT,PRIMARY KEY(day,code));
          CREATE TABLE IF NOT EXISTS coverage (code TEXT,day TEXT,context TEXT,PRIMARY KEY(code,day));
          CREATE TABLE IF NOT EXISTS instruments (code TEXT PRIMARY KEY,context TEXT);
          CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY,time TEXT,code TEXT,message TEXT);
          CREATE TABLE IF NOT EXISTS exit_requests (lot_id INTEGER PRIMARY KEY,day TEXT,minute INTEGER,reason TEXT);
          CREATE TABLE IF NOT EXISTS entry_decisions (
            day TEXT,strategy TEXT,code TEXT,reason TEXT,category TEXT,title TEXT,detail TEXT,facts TEXT,
            first_seen TEXT,last_seen TEXT,observations INTEGER DEFAULT 1,
            PRIMARY KEY(day,strategy,code,reason));
          CREATE TABLE IF NOT EXISTS fills (
            id INTEGER PRIMARY KEY,client_id TEXT,day TEXT,code TEXT,side TEXT,quantity INTEGER,
            price TEXT,gross TEXT,fee TEXT,cashflow TEXT,realized_pnl TEXT,confirmed_at TEXT,
            cumulative_qty INTEGER,source TEXT,reason TEXT,multiple INTEGER,lot_id INTEGER,
            UNIQUE(client_id,cumulative_qty));
        ''')
        self.db.commit()
        if 'multiple' not in {row[1] for row in self.db.execute('PRAGMA table_info(orders)')}:
            self.db.execute('ALTER TABLE orders ADD COLUMN multiple INTEGER DEFAULT 2');self.db.commit()
        if 'submitted_at' not in {row[1] for row in self.db.execute('PRAGMA table_info(orders)')}:
            self.db.execute('ALTER TABLE orders ADD COLUMN submitted_at TEXT');self.db.commit()
        with self.db:
            for row in self.db.execute('SELECT * FROM orders WHERE filled>0 AND NOT EXISTS(SELECT 1 FROM fills WHERE fills.client_id=orders.client_id)').fetchall():
                price=Decimal(row['fill_value'])/row['filled']
                lot=self.db.execute('SELECT buy FROM lots WHERE id=?',(row['lot_id'],)).fetchone() if row['lot_id'] else None
                realized=(price-Decimal(lot[0]))*row['filled']*250000-row['filled']*1000 if row['side']=='SELL' and lot else None
                self._save_fill(row,row['filled'],price,realized,None,'legacy_cumulative',row['filled'])

    def _save_fill(self,order,quantity,price,realized,at,source,cumulative):
        gross=price*quantity*250000;fee=Decimal(quantity*500)
        cash=-(gross+fee) if order['side']=='BUY' else gross-fee
        self.db.execute('''INSERT INTO fills(client_id,day,code,side,quantity,price,gross,fee,cashflow,realized_pnl,
            confirmed_at,cumulative_qty,source,reason,multiple,lot_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (order['client_id'],order['day'],order['code'],order['side'],quantity,str(price),str(gross),str(fee),str(cash),
             str(realized) if realized is not None else None,at,cumulative,source,order['reason'],order['multiple'],order['lot_id']))

    def begin(self,client_id,day,code,side,qty,price,p0,reason,lot_id=None,multiple=2,submitted_at=None):
        try:
            self.db.execute('INSERT INTO orders(client_id,day,code,side,qty,price,p0,reason,status,lot_id,multiple,submitted_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (client_id,day,code,side,qty,str(price),str(p0),reason,'SUBMITTING',lot_id,multiple,submitted_at))
            self.db.commit();return True
        except sqlite3.IntegrityError:self.db.rollback();return False

    def accepted(self,client_id,number):
        local=self.db.execute('SELECT day FROM orders WHERE client_id=?',(client_id,)).fetchone()
        for row in self.db.execute('SELECT broker_id FROM orders WHERE day=? AND broker_id IS NOT NULL AND client_id!=?',(local['day'],client_id)):
            if order_number(row['broker_id'])==order_number(number):raise ValueError('같은 날짜의 주문번호 중복')
        self.db.execute("UPDATE orders SET broker_id=?,status='ACCEPTED' WHERE client_id=?",(number,client_id));self.db.commit()

    def bind(self,fingerprint):
        row=self.db.execute("SELECT value FROM metadata WHERE key='account'").fetchone()
        if row and row[0]!=fingerprint:raise ValueError('원장에 연결된 모의계좌가 다릅니다. 별도 runtime 경로를 사용하세요.')
        self.db.execute("INSERT OR IGNORE INTO metadata VALUES('account',?)",(fingerprint,));self.db.commit()

    def state(self,client_id,status):
        self.db.execute('UPDATE orders SET status=? WHERE client_id=?',(status,client_id));self.db.commit()

    def pending(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM orders WHERE status IN ('SUBMITTING','UNKNOWN','ACCEPTED','PARTIAL','CANCEL_PENDING')")]

    def active_lots(self):return [dict(row) for row in self.db.execute('SELECT * FROM lots WHERE remaining>0 ORDER BY id')]

    def save_candle(self,code,candle):
        if not candle.valid():return
        self.db.execute('INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?)',(code,candle.date,candle.minute,
                        str(candle.open),str(candle.high),str(candle.low),str(candle.close),candle.volume));self.db.commit()

    def candles(self,code,day):
        from .market import Candle
        return {r['minute']:Candle(r['day'],r['minute'],*(Decimal(r[k]) for k in ('op','hi','lo','cl')),r['vol'])
                for r in self.db.execute('SELECT * FROM candles WHERE code=? AND day=?',(code,day))}

    def previous_date(self,day):
        return self.db.execute('SELECT MAX(day) FROM candles WHERE day<?',(day,)).fetchone()[0]

    def meta(self,key,default=None):
        row=self.db.execute('SELECT value FROM metadata WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self,key,value):
        self.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',(key,json.dumps(value)));self.db.commit()

    def coverage(self,code,day):
        row=self.db.execute('SELECT context FROM coverage WHERE code=? AND day=?',(code,day)).fetchone()
        return json.loads(row[0]) if row else None

    def save_coverage(self,code,day,context):
        self.db.execute('INSERT OR REPLACE INTO coverage VALUES(?,?,?)',(code,day,json.dumps(context)));self.db.commit()

    def save_instruments(self,items):
        from dataclasses import asdict
        with self.db:
            for item in items:self.db.execute('INSERT OR REPLACE INTO instruments VALUES(?,?)',(item.code,json.dumps(asdict(item))))

    def load_instruments(self):
        from .market import Instrument
        return [Instrument(**json.loads(row[0])) for row in self.db.execute('SELECT context FROM instruments')]

    def save_event(self,event):
        with self.db:
            self.db.execute('INSERT INTO events(time,code,message) VALUES(?,?,?)',(event['time'],event['code'],event['message']))
            self.db.execute('DELETE FROM events WHERE id < (SELECT MAX(id)-1000 FROM events)')

    def events(self):
        return [dict(row) for row in self.db.execute('SELECT time,code,message FROM events ORDER BY id DESC LIMIT 40')][::-1]

    def signal_contexts(self,day):
        return {r[0]:json.loads(r[1]) for r in self.db.execute('SELECT code,context FROM signals WHERE day=?',(day,))}

    def request_exit(self,lot_id,day,minute,reason):
        self.db.execute('INSERT OR IGNORE INTO exit_requests VALUES(?,?,?,?)',(lot_id,day,minute,reason));self.db.commit()

    def exit_request(self,lot_id):
        row=self.db.execute('SELECT * FROM exit_requests WHERE lot_id=?',(lot_id,)).fetchone()
        return dict(row) if row else None

    def save_signal(self,day,code,context):
        value=json.dumps(context,sort_keys=True)
        before=self.db.execute('SELECT context FROM signals WHERE day=? AND code=?',(day,code)).fetchone()
        if before and before[0]==value:return False
        self.db.execute('INSERT OR REPLACE INTO signals VALUES(?,?,?)',(day,code,value));self.db.commit()
        return True

    def save_entry_decision(self,day,strategy,code,reason,category,title,detail,facts,at):
        code=code or ''
        before=self.db.execute('SELECT last_seen,title,detail,facts FROM entry_decisions WHERE day=? AND strategy=? AND code=? AND reason=?',
                               (day,strategy,code,reason)).fetchone()
        if before and before[0][:16]==at[:16]:
            if category not in ('filled','submitted','unfilled','rejected','unknown') or tuple(before)[1:]==(title,detail,json.dumps(facts)):return False
            self.db.execute('UPDATE entry_decisions SET category=?,title=?,detail=?,facts=?,last_seen=? WHERE day=? AND strategy=? AND code=? AND reason=?',
                (category,title,detail,json.dumps(facts),at,day,strategy,code,reason));self.db.commit();return True
        with self.db:
            self.db.execute('''INSERT INTO entry_decisions VALUES(?,?,?,?,?,?,?,?,?,?,1)
                ON CONFLICT(day,strategy,code,reason) DO UPDATE SET category=excluded.category,title=excluded.title,
                detail=excluded.detail,facts=excluded.facts,last_seen=excluded.last_seen,observations=observations+1''',
                (day,strategy,code,reason,category,title,detail,json.dumps(facts),at,at))
        return True

    def budget_used(self,day):
        # Reserve unfilled orders too, including ambiguous/cancel-pending submissions.
        rows=self.db.execute("SELECT * FROM orders WHERE day=? AND side='BUY' AND status!='REJECTED'",(day,))
        total=Decimal(0)
        for row in rows:
            filled=int(row['filled']);remaining=0 if row['status'] in ('CANCELLED','FILLED') else int(row['qty'])-filled
            total+=Decimal(row['fill_value'])*250000+filled*500+remaining*(Decimal(row['price'])*250000+500)
        return total

    def cumulative_fill(self,number,quantity,average,multiple,terminal=False,day=None,confirmed_at=None):
        rows=[row for row in self.db.execute('SELECT * FROM orders WHERE broker_id IS NOT NULL'+(' AND day=?' if day else ''),
                                             (day,) if day else ()).fetchall()
              if order_number(row['broker_id'])==order_number(number)]
        if not rows:return False
        if len(rows)!=1:raise ValueError('주문일 없이 재사용 주문번호를 처리할 수 없습니다.')
        row=rows[0]
        average=Decimal(str(average));quantity=int(quantity)
        if quantity<int(row['filled']) or quantity>int(row['qty']):raise ValueError('체결 수량 불일치')
        delta=quantity-int(row['filled'])
        if not delta:
            if terminal and row['status']!='FILLED':self.state(row['client_id'],'CANCELLED')
            return False
        value=average*quantity;delta_value=value-Decimal(row['fill_value']);price=delta_value/delta
        if not price.is_finite() or price<=0:raise ValueError('체결 금액 불일치')
        # Lot creation/reduction and cumulative quantity commit together or roll back together.
        with self.db:
            realized=None
            if row['side']=='BUY':
                p0=Decimal(row['p0']);target=price*row['multiple']
                tick=Decimal('.05') if target>=10 else Decimal('.01')
                target=(target/tick).to_integral_value(rounding='ROUND_CEILING')*tick
                stop=(p0*Decimal('.0991')/Decimal('.01')).to_integral_value(rounding='ROUND_FLOOR')*Decimal('.01') if price>=p0 else None
                self.db.execute('INSERT INTO lots(client_id,code,day,qty,remaining,buy,p0,target,stop) VALUES(?,?,?,?,?,?,?,?,?)',
                     (row['client_id'],row['code'],row['day'],delta,delta,str(price),str(p0),str(target),str(stop) if stop is not None else None))
            else:
                lot=self.db.execute('SELECT * FROM lots WHERE id=?',(row['lot_id'],)).fetchone()
                if not lot or delta>lot['remaining']:raise ValueError('보유 수량 초과 매도')
                pnl=(price-Decimal(lot['buy']))*delta*250000-delta*1000
                realized=pnl
                self.db.execute('UPDATE lots SET remaining=remaining-?,pnl=? WHERE id=?',(delta,str(Decimal(lot['pnl'])+pnl),lot['id']))
            status='FILLED' if quantity==int(row['qty']) else 'CANCELLED' if terminal else 'PARTIAL'
            self.db.execute('UPDATE orders SET filled=?,fill_value=?,status=? WHERE client_id=?',(quantity,str(value),status,row['client_id']))
            self._save_fill(row,delta,price,realized,confirmed_at or datetime.now(timezone.utc).isoformat(),'cumulative_delta',quantity)
        return True

    def settle_expired(self,lot_id,price,at):
        """Cash settlement of a lot still held after its last trading day.

        Recorded as a SELL fill at the settlement value with no order fee; the realized
        P&L carries the entry fee (500원/계약) that the buy fill already paid.
        """
        lot=self.db.execute('SELECT * FROM lots WHERE id=?',(lot_id,)).fetchone()
        if not lot or lot['remaining']<=0:return None
        price=Decimal(str(price))
        if not price.is_finite() or price<0:raise ValueError('만기 결제가 오류')
        order=self.db.execute('SELECT multiple FROM orders WHERE client_id=?',(lot['client_id'],)).fetchone()
        qty=lot['remaining'];gross=price*qty*250000
        pnl=(price-Decimal(lot['buy']))*qty*250000-qty*500
        with self.db:
            self.db.execute('UPDATE lots SET remaining=0,pnl=? WHERE id=?',(str(Decimal(lot['pnl'])+pnl),lot_id))
            self.db.execute('''INSERT INTO fills(client_id,day,code,side,quantity,price,gross,fee,cashflow,realized_pnl,
                confirmed_at,cumulative_qty,source,reason,multiple,lot_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (f'expiry:lot{lot_id}',lot['day'],lot['code'],'SELL',qty,str(price),str(gross),'0',str(gross),str(pnl),
                 at,qty,'expiry_settlement','EXPIRY',order['multiple'] if order else 2,lot_id))
        return pnl

    def summary(self):
        return {'orders':self.db.execute('SELECT COUNT(*) FROM orders').fetchone()[0],
                'filledQuantity':self.db.execute("SELECT COALESCE(SUM(filled),0) FROM orders WHERE side='BUY'").fetchone()[0],
                'openQuantity':sum(row['remaining'] for row in self.active_lots()),
                'realizedPnl':float(sum((Decimal(row[0]) for row in self.db.execute('SELECT pnl FROM lots')),Decimal(0)))}

    def close(self):self.db.close()
