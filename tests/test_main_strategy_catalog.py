"""Single main registry, preserved fills, period filters and real XLSX export."""
import csv
import io
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.app.main import app
from backend.app.strategy_analysis_service import StrategyAnalysisService


class MainCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = StrategyAnalysisService()
        cls.client = TestClient(app)

    def test_only_main_is_registered_and_named(self):
        catalog = self.service.strategy_version_catalog()
        self.assertEqual(catalog['count'],5)
        self.assertEqual(catalog['defaultStrategyVersion'],'S1-v0.2')
        self.assertEqual({item['version'] for item in catalog['strategies']},{f'S1-v0.{n}' for n in range(2,7)})
        main = next(item for item in catalog['strategies'] if item['version']=='S1-v0.2')
        self.assertEqual({item['metadata']['title'] for item in catalog['strategies']},{'하프컷 리버스_base'})
        self.assertEqual(main['metadata']['family'],'S1')
        self.assertEqual(main['summary']['totalPnl'],26708000)
        doc = self.service.strategy_version_logic('S1-v0.2')['document']
        self.assertTrue(doc['available'])
        self.assertIn('S1-v0.2',doc['content'])
        self.assertIn('하프컷 리버스_base',doc['content'])

    def test_all_five_variants_have_identical_entries_and_distinct_exits(self):
        before=None
        for multiple in range(2,7):
            version=f'S1-v0.{multiple}'
            detail=self.service.strategy_version_detail(version,'2026')
            self.assertEqual(detail['metadata']['targetMultiple'],multiple)
            data=self.service.strategy_trade_records(version,False)
            entries=sorted((record['date'],record['code'],trade['minute'],trade['price'],trade['quantity']) for record in data['records'] for trade in record['trades'] if trade['side']=='BUY')
            self.assertEqual(len(entries),752)
            if before is not None:self.assertEqual(entries,before)
            before=entries
            self.assertEqual(sum(t['realizedPnl'] for r in data['records'] for t in r['trades'] if t['side']=='SELL'),data['summary']['totalPnl'])
        response=self.client.get('/api/strategy-analysis/export',params={'strategies':'S1-v0.6','year':'2026'})
        book=load_workbook(io.BytesIO(response.content),read_only=True,data_only=True)
        self.assertEqual(book.worksheets[0].cell(2,6).value,186138500)

    def test_renaming_does_not_change_any_fill(self):
        def rows(path):
            with path.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
        old = rows(self.service.output_dir/'strategy11_v02_x2_trades.csv')
        new = rows(self.service.output_dir/'strategy1_main_v02_x2_trades.csv')
        self.assertEqual(len(new),1504)
        for before,after in zip(old,new):
            self.assertEqual(set(before),set(after))
            for key in before:
                if key=='strategy':self.assertEqual(after[key],'S1-v0.2')
                elif key=='execution_id':self.assertEqual(after[key],before[key].replace('S11-v0.2','S1-v0.2'))
                else:self.assertEqual(after[key],before[key],key)

    def test_retired_routes_and_versions_are_not_accessible(self):
        for path in ('/api/strategy-pair/summary','/api/backtest/options','/api/strategy-analysis/strategy-1','/api/strategy-analysis/strategy-5'):
            self.assertEqual(self.client.get(path).status_code,404)
        for old in ('S1-v0.1','S8-v0.2','S10-v0.2','S11-v0.2'):
            self.assertEqual(self.client.get('/api/strategy-analysis/version-detail',params={'strategy':old}).status_code,400)

    def test_year_and_custom_dates_rebase_to_identical_seed(self):
        s=self.service.strategy_version_detail('S1-v0.2','2026')
        self.assertEqual((s['summary']['initialCash'],s['summary']['totalPnl']),(20000000,51948500))
        self.assertEqual((s['dataAvailability']['candidateDays'],s['dataAvailability']['computedDays'],s['dataAvailability']['excludedDays']),(75,63,12))
        january=self.service.strategy_version_detail('S1-v0.2','2026','20260101','20260131')
        self.assertTrue(all(row['date'].startswith('202601') for row in january['daily']))
        self.assertEqual(january['daily'][0]['startCash'],20000000)
        self.assertEqual(sum(row['pnl'] for row in january['daily']),january['summary']['totalPnl'])
        with self.assertRaises(ValueError):self.service.strategy_version_detail('S1-v0.2',None,'20260201','20260101')

    def test_excel_uses_same_selected_period_and_per_lot_net_pnl(self):
        response=self.client.get('/api/strategy-analysis/export',params={'strategies':'S1-v0.2','year':'2026'})
        self.assertEqual(response.status_code,200)
        self.assertIn('spreadsheetml',response.headers['content-type'])
        self.assertEqual(response.headers['content-disposition'],'attachment; filename="halfcut_reverse_base.xlsx"')
        book=load_workbook(io.BytesIO(response.content),read_only=True,data_only=True)
        summary,daily,trades=book.worksheets[0],book.worksheets[2],book.worksheets[3]
        self.assertEqual(summary.cell(2,2).value,'하프컷 리버스_base')
        self.assertEqual(summary.cell(2,6).value,51948500)
        self.assertEqual(trades.max_row,1061)
        self.assertEqual(sum(row[11] or 0 for row in trades.iter_rows(min_row=2,values_only=True)),51948500)
        self.assertEqual(sum(row[4] for row in daily.iter_rows(min_row=2,values_only=True)),51948500)
        self.assertTrue(all(row[1].year==2026 for row in trades.iter_rows(min_row=2,values_only=True)))
        self.assertTrue(all(row[14] and row[29] and row[30] for row in trades.iter_rows(min_row=2,values_only=True)))
        self.assertEqual(book.worksheets[4].max_row,13)

    def test_excel_custom_range_and_unknown_version(self):
        r=self.client.get('/api/strategy-analysis/export',params={'strategies':'S1-v0.2','start_date':'20260112','end_date':'20260112'})
        self.assertEqual(r.status_code,200)
        book=load_workbook(io.BytesIO(r.content),read_only=True,data_only=True)
        self.assertTrue(all(row[1].strftime('%Y%m%d')=='20260112' for row in book.worksheets[3].iter_rows(min_row=2,values_only=True)))
        self.assertEqual(self.client.get('/api/strategy-analysis/export',params={'strategies':'S11-v0.2'}).status_code,400)
        self.assertEqual(self.client.get('/api/strategy-analysis/export',params={'strategies':'S1-v0.2','start_date':'20260201','end_date':'20260101'}).status_code,400)

    def test_seed_replay_retains_cash_constraint(self):
        result=self.service.strategy_seed_backtest('S1-v0.2',20000000)
        self.assertGreater(result['execution']['skippedTradeDays'],0)
        self.assertTrue(all(row['endCash']>=0 for row in result['daily']))
        funded=self.service.strategy_seed_backtest('S1-v0.2',1000000000)
        self.assertEqual(funded['execution']['skippedTradeDays'],0)
        self.assertEqual(funded['summary']['totalPnl'],26708000)

    def test_comparison_requires_two_and_filters_the_same_year(self):
        with self.assertRaises(ValueError):self.service.strategy_version_comparison(['S1-v0.2'])
        source=self.service._trade_sources()['S1-v0.2']
        # A second temporary registration tests the generic comparison path; it is never exposed by the app.
        with patch.object(self.service,'_trade_sources',return_value={'S1-v0.2':source,'test-comparison':source}):
            result=self.service.strategy_version_comparison(['S1-v0.2','test-comparison'],'2026')
        self.assertEqual(result['selectedCount'],2)
        for series in result['series']:
            self.assertTrue(all(row['date'].startswith('2026') for row in series['points']))
            self.assertEqual(series['totalPnl'],51948500)
            self.assertAlmostEqual(series['points'][-1]['returnPct'],259.7425)


if __name__=='__main__':unittest.main()
