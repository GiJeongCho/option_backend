"""Read-only explanations of the real entry checks; no order or signal side effects."""
import json
import sqlite3
from decimal import Decimal


def explanation(reason,title,detail,category='waiting',**facts):
    return {'reason':reason,'title':title,'detail':detail,'category':category,'facts':facts}


def hhmm(minute):return f'{minute//100:02d}:{minute%100:02d}'


def entry_gates(worker,now):
    day=now.strftime('%Y%m%d');minute=now.hour*100+now.minute
    if not worker.settings.autostart:
        return [explanation('AUTO_START_OFF','자동 시작 꺼짐','백엔드의 모의 작업자 자동 시작이 꺼져 있어 매수 판단을 실행하지 않습니다.')]
    if worker.status=='stopped':
        return [explanation('WORKER_STOPPED','모의 작업자 정지','모의 작업자가 실행 중이 아닙니다. 정지 중의 매수 신호는 평가하지 않습니다.')]
    if not worker.authenticated:
        return [explanation('AUTH_WAIT','모의 인증 대기','모의 인증·설정 확인이 완료되지 않았습니다. '+worker.reason)]
    reasons=[]
    if worker.status in ('waiting','paused','configuration_required'):
        reasons.append(explanation('SERVICE_WAIT','운영 조건 확인 대기',worker.reason))
    if worker.halted:
        cause=getattr(worker,'halt_detail','')
        reasons.append(explanation('ACCOUNT_CHECK','주문·잔고 대조 대기','미확인 주문 또는 계좌와 원장의 불일치가 있어 신규 매수를 보류합니다.'+(f' 사유: {cause}' if cause else ''),cause=cause))
    if worker.ledger and worker.ledger.budget_used(day)>=Decimal(worker.settings.daily_budget):
        reasons.append(explanation('DAILY_BUDGET_USED','하루 공유 매수 예산 소진','체결·수수료·미체결 주문 예약분이 하루 500만원 한도에 도달했습니다.'))
    expiry=worker.universe[0].expiry if worker.universe else None
    if expiry and expiry!=day:
        reasons.append(explanation('NOT_EXPIRY','오늘은 만기일이 아님',f'오늘 {day} · 선택된 옵션의 실제 만기 {expiry}. 이 전략은 만기 당일에만 신규 매수합니다.',actualExpiry=expiry))
    elif expiry is None:
        reasons.append(explanation('EXPIRY_CHECK','매매할 만기 확인 중','공식 종목표와 실제 만기일을 확인한 뒤 매수 판단을 시작합니다.'))
    if minute<911:
        reasons.append(explanation('OPENING_WAIT','기준가 P0 관측 중','09:00~09:10 관측 봉이 확정되는 09:11까지 기다립니다.'))
    elif minute>1519:
        reasons.append(explanation('MARKET_CLOSED','정규장 종료','09:00~15:19 정규장 밖이므로 신규 매수하지 않습니다.'))
    elif minute>1100:
        reasons.append(explanation('ENTRY_TIME_ENDED','신규 매수 시간 종료','신규 매수는 11:00까지입니다. 보유분의 청산 관리는 별도로 진행합니다.'))
    if not worker.data_ready or worker.recovery_needed:
        model=worker.signals
        blocked=model.blocked if model else ''
        if blocked=='P0 적격 종목 없음':
            reasons.append(explanation('NO_P0_CANDIDATE','P0 조건을 만족하는 종목 없음','09:00~09:10 실제 거래 봉에서 기준가 0.40~1.20에 해당하는 매수 후보를 찾지 못했습니다.'))
        elif blocked and '구독 한도' in blocked:
            reasons.append(explanation('SUBSCRIPTION_LIMIT','전체 후보 시세 구독 범위 초과',blocked))
        elif getattr(worker,'full_ready',False) and (worker.bars.suspect or worker.repair_codes):
            verifying=len(worker.bars.suspect);repairing=len(worker.repair_codes)
            reasons.append(explanation('LIVE_MINUTE_CHECK','실시간 분봉 확인·보충 중',
                f'시세 재연결 후 누적거래량 확인 대기 {verifying}종목 · 틱 누락으로 REST 보충 {repairing}종목. 확인이 끝날 때까지 신규 매수하지 않습니다.',
                verifying=verifying,repairing=repairing))
        else:
            count=worker.recovery_state.get('missing',0);previous=worker.recovery_state.get('previousDate')
            detail=blocked or '당일·전일의 확정 분봉과 기존 신호를 복구하고 있습니다.'
            reasons.append(explanation('DATA_RECOVERY','분봉·갭보정 자료 준비 대기',f'{detail} 전일 기준 {previous or "확인 중"} · 부족/미완료 {count}종목.',missing=count,previousDate=previous))
    if worker.stream_state!='connected':
        reasons.append(explanation('QUOTE_CONNECTION','실시간 시세 연결 대기','WebSocket 구독·재연결이 완료되어야 최신 시세로 주문할 수 있습니다.'))
    return reasons


def candidate_wait(model,code,minute):
    pair=model.pair_for(code)
    if pair is None:return explanation('NO_OPPOSITE','반대편 짝 없음','같은 만기·주차에서 P0 조건을 만족하는 반대 옵션이 없습니다.',category='excluded')
    signal=model.halves.get(pair);own=model.halves.get(code)
    if own is not None and (signal is None or own<=signal or minute>own):
        return explanation('OWN_HALVED','본인 반토막으로 매수 제외',f'매수 후보가 {hhmm(own)}에 자기 P0 절반 이하로 확인되어 추가 매수하지 않습니다.',category='excluded',ownHalfMinute=own,p0=str(model.p0[code]))
    if signal is None:
        return explanation('OPPOSITE_SIGNAL_WAIT','반대편 반토막 신호 대기',f'고정 반대 짝 {pair}의 확정 종가가 P0 {model.p0[pair]}의 절반 {model.p0[pair]/2} 이하로 내려온 신호가 아직 없습니다.',pair=pair,pairP0=str(model.p0[pair]))
    if signal>=1100:return explanation('SIGNAL_TOO_LATE','신호 발생 시간이 늦음',f'반대편 신호가 {hhmm(signal)}에 발생해 11:00 이전 신호 조건을 만족하지 않습니다.',category='excluded',signalMinute=signal)
    if signal not in model.bars[code]:
        return explanation('SIGNAL_BAR_MISSING','신호 시각의 매수 종목 분봉 없음',f'반대편 신호 {hhmm(signal)}에 이 종목의 실제 거래 분봉이 없어 진입 분기를 판단하지 못했습니다.',signalMinute=signal,pair=pair)
    plan=model.plans.get(code)
    if not plan:return explanation('PLAN_WAIT','진입 분기 확인 대기','반대편 신호와 매수 종목의 실제 종가를 확인하고 있습니다.',pair=pair)
    if plan['activation'] is None:
        previous=model.prior.get(code,{})
        if not previous:return explanation('PRIOR_MINUTES_MISSING','전일 분봉 부족','동일 옵션의 전일 분봉이 없어 갭보정 MA120을 계산할 수 없습니다.')
        return explanation('MA120_WAIT','갭보정 MA120 상향돌파 대기',f'반대편 {pair}의 {hhmm(signal)} 신호 당시 종가가 P0 이상이므로, 가격 종가의 갭보정 MA120 상향돌파를 기다립니다.',pair=pair,signalMinute=signal,p0=str(model.p0[code]))
    if minute<=plan['activation']:
        return explanation('NEXT_MINUTE_WAIT','확정 신호 다음 분봉 대기',f'활성화 시각은 {hhmm(plan["activation"])}이며 그 다음 거래 가능 분부터 매수합니다.',activationMinute=plan['activation'])
    return None


def read_report(worker,selected_day=None,limit=150):
    now=worker.clock();day=selected_day or now.strftime('%Y%m%d')
    report={'date':day,'availableDates':[],'records':[],'recordingAvailable':False,
            'currentReasons':entry_gates(worker,now) if day==now.strftime('%Y%m%d') else [],
            'summary':{'orderRequests':0,'filledQuantity':0,'pendingOrders':0,'rejectedOrders':0,'cancelledOrders':0}}
    db=worker.ledger.db if worker.ledger else None;owned=False
    try:
        if db is None:
            path=worker.settings.runtime/'ledger.sqlite3'
            if not path.exists():return report
            db=sqlite3.connect('file:'+path.as_posix()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row;owned=True
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'orders' in tables:
            report['availableDates']=[r[0] for r in db.execute('SELECT DISTINCT day FROM orders ORDER BY day DESC')]
            orders=[dict(r) for r in db.execute("SELECT status,filled FROM orders WHERE day=? AND side='BUY'",(day,))]
            report['summary']={'orderRequests':len(orders),'filledQuantity':sum(r['filled'] for r in orders),
                'pendingOrders':sum(r['status'] in ('SUBMITTING','UNKNOWN','ACCEPTED','PARTIAL','CANCEL_PENDING') for r in orders),
                'rejectedOrders':sum(r['status']=='REJECTED' for r in orders),'cancelledOrders':sum(r['status']=='CANCELLED' for r in orders)}
        if 'entry_decisions' in tables:
            report['recordingAvailable']=True
            report['availableDates']=sorted(set(report['availableDates'])|{r[0] for r in db.execute('SELECT DISTINCT day FROM entry_decisions')},reverse=True)
            query='SELECT * FROM entry_decisions WHERE day=? ORDER BY last_seen DESC,code,reason'
            args=(day,)
            if limit is not None:query+=' LIMIT ?';args=(day,limit)
            for row in db.execute(query,args):
                item=dict(row);item['facts']=json.loads(item['facts']);report['records'].append(item)
        return report
    except (sqlite3.Error,ValueError,TypeError):
        report['readError']='판단 기록을 읽을 수 없습니다. 기록이 없는 사유를 추정하지 않습니다.'
        return report
    finally:
        if owned:db.close()
