"""Read-only per-lot workbook and raw execution reconciliation for S11."""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from audit_s10_workbooks import workbook_rows, code_key, equal, digest

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / 'output'


def read(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def signature(lot):
    return tuple(lot[k] for k in ('date', 'code', 'entry_minute', 'entry_price', 'quantity',
                                'exit_minute', 'exit_price', 'exit_quantity', 'buy_principal',
                                'gross_sales', 'fees', 'pnl', 'reason'))


def run():
    result = {'scope': 'Read-only; workbook formulas and every S11 lot, raw buy/sell rows; no external official expiry mapping',
              'workbooks': {}, 'raw_execution': {}}
    tapes = {}
    needed = defaultdict(set)
    for m in (2, 3, 4, 5):
        tape = read(OUT / f'strategy11_v0{m}_x{m}_trades.csv')
        tapes[m] = tape
        path, = (ROOT / 'backend/test').glob(f'*_{m}배청산_2026_*.xlsx')
        expected, info = workbook_rows(path, m)
        actual = []
        for buy, sell in zip(tape[::2], tape[1::2]):
            assert buy['execution_id'] == sell['execution_id']
            needed[buy['source_buy_file']].add(int(buy['source_buy_row']))
            needed[sell['source_sell_file']].add(int(sell['source_sell_row']))
            if not buy['date'].startswith('2026'): continue
            actual.append(dict(date=buy['date'], code=code_key(buy['code']), entry_minute=int(buy['minute']),
                               entry_price=float(buy['price']), quantity=int(buy['quantity']), exit_minute=int(sell['minute']),
                               exit_price=float(sell['price']), exit_quantity=int(sell['quantity']),
                               buy_principal=int(buy['principal']), gross_sales=int(sell['principal']),
                               fees=int(buy['fee'])+int(sell['fee']), pnl=int(buy['cash_flow'])+int(sell['cash_flow']), reason=sell['reason']))
        ec, ac = Counter(map(signature, expected)), Counter(map(signature, actual))
        missing, extra = list((ec-ac).elements()), list((ac-ec).elements())
        result['workbooks'][str(m)] = {'path': str(path.relative_to(ROOT)), 'sha256': digest(path),
            'expected_lots': len(expected), 'actual_lots': len(actual), 'identical_lots': sum((ec & ac).values()),
            'missing': missing, 'extra': extra, 'formula_checks': info}
        assert not missing and not extra, f'x{m}: workbook lots differ: {missing[:1]}, {extra[:1]}'
        assert not info['independent_formula_issues'] and not info['formula_errors'] and not info['formula_cache_missing']

    # Select physical CSV rows independently of the trading engine's loader.
    raw = {}
    for ordinal, (name, indices) in enumerate(needed.items(), 1):
        found = {}
        with (ROOT / name).open(encoding='cp949', newline='') as stream:
            for number, row in enumerate(csv.DictReader(stream), 2):
                if number in indices: found[number] = row
        assert len(found) == len(indices), (name, indices-set(found))
        raw[name] = found
        if ordinal % 50 == 0: print(f'S11 raw-row audit {ordinal}/{len(needed)}', flush=True)
    count = 0
    for m, tape in tapes.items():
        budgets = defaultdict(lambda: 5_000_000)
        last_key = {}
        for buy, sell in zip(tape[::2], tape[1::2]):
            b = raw[buy['source_buy_file']][int(buy['source_buy_row'])]
            s = raw[sell['source_sell_file']][int(sell['source_sell_row'])]
            for trade, row in ((buy, b), (sell, s)):
                assert trade['code'] == row['종목코드'] and trade['date'] == row['거래일자']
                assert int(trade['minute']) == int(row['기준시각']) and row['시장ID'] == 'DRV'
                assert 900 <= int(trade['minute']) <= 1519 and int(float(row['거래량'])) > 0
            oc = round(float(b['시가'])*100)
            price = oc+(1 if oc < 1000 else 5)
            assert equal(float(buy['price']), price/100)
            p0 = round(float(buy['own_p0'])*100)
            assert price <= round(float(b['고가'])*100) and price*2 > p0
            assert int(buy['minute']) > int(buy['activation_minute']) and int(buy['minute']) <= 1100
            qty = min(budgets[buy['date']] // (price*2500), int(float(b['거래량']))//10)
            assert int(buy['quantity']) == qty
            assert int(buy['quantity_by_budget']) == budgets[buy['date']] // (price*2500)
            assert int(buy['quantity_by_volume']) == int(float(b['거래량']))//10
            assert int(buy['budget_before']) == budgets[buy['date']]
            budgets[buy['date']] -= qty*(price*2500+500)
            assert int(buy['budget_after']) == budgets[buy['date']]
            key = (int(buy['minute']), p0, buy['code'].removeprefix('KR4'), buy['signal_code'].removeprefix('KR4'), int(buy['signal_minute']), int(buy['activation_minute']))
            assert buy['date'] not in last_key or key >= last_key[buy['date']]
            last_key[buy['date']] = key
            target = price*m
            if target >= 1000: target = ((target+4)//5)*5
            so, sh, sl, sc = [round(float(s[k])*100) for k in ('시가', '고가', '저가', '종가')]
            stop = None if price < p0 else p0*991//10000
            if sell['reason'].startswith('TARGET_'):
                assert sh >= target+(5 if target>=1000 else 1)
                assert stop is None or sl > stop
                expected = max(target, so)
            elif sell['reason'] == 'STOP_P0_0991':
                assert stop is not None and sl <= stop
                expected = min(stop, so, sh)
            else:
                assert sell['reason'] == 'LAST_TRADE_CLOSE'
                expected = sc
            assert equal(float(sell['price']), expected/100)
            assert int(sell['minute']) > int(buy['minute'])
            assert int(buy['principal']) == price*2500*qty and int(sell['principal']) == expected*2500*qty
            assert int(buy['fee']) == int(sell['fee']) == qty*500
            count += 1
    manifest = json.loads((OUT/'strategy11_manifest.json').read_text(encoding='utf-8'))
    assert manifest['code_sha256'] == digest(Path(__file__).with_name('strategy11_halfcut_main_backtest.py'))
    assert manifest['engine_code_sha256'] == digest(Path(__file__).with_name('halfcut_main_spec_backtest.py'))
    result['raw_execution'] = {'lots_verified': count, 'source_csv_files': len(needed),
        'physical_source_rows': sum(len(x) for x in raw.values()), 'code_fingerprints_match': True}
    path = OUT/'strategy11_reproduction_audit.json'
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'workbook_identical_lots': {m:r['identical_lots'] for m,r in result['workbooks'].items()},
                      'raw_execution': result['raw_execution']}, ensure_ascii=False))


if __name__ == '__main__': run()
