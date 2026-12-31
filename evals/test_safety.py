"""Negative cases run in empty temporary roots, never in the operational journal."""
import ast
import os
import itertools
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from decimal import Decimal
from openpyxl import Workbook, load_workbook
from kernel import excel, journal as j, release_gate
from tools import capture, review, sync, work
from tools.tables import number, Table
from ops import main

ROOT = Path(__file__).resolve().parents[1]


@patch.dict(os.environ, OPS_SESSIONS='')
class Safety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root/j.EVENTS).mkdir(parents=True)
        shutil.copy(ROOT/j.EVENTS/j.SEED, self.root/j.EVENTS)

    def table(self, body, name='input.csv'):
        path = self.root/name
        path.write_text(body, encoding='utf8')
        t = Table()
        t.read(path)
        return t

    def call(self, *args):
        with patch.object(sys, 'argv', ['ops.py', *map(str, args)]):
            return main(self.root)

    def test_only_drafts(self):
        for path in [ROOT/'ops.py', *ROOT.glob('kernel/*.py'), *ROOT.glob('tools/*.py')]:
            for node in ast.walk(ast.parse(path.read_text(encoding='utf8'))):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [x.name for x in node.names] if isinstance(node, ast.Import) else [node.module]
                    for name in names:
                        self.assertNotIn(name.split('.')[0], ['socket','requests','urllib','webbrowser','http','smtplib','ctypes'])
                if isinstance(node, ast.Call):
                    self.assertNotIn(ast.unparse(node.func), ['eval', 'exec', 'os.system', 'subprocess.Popen'])
        html = self.call('listing', '--site', 'UK', '--description', 'Length <b>\nHow to Use\nPlug in.\nImportant Notes\nCheck polarity.')
        self.assertIn('&lt;b&gt;', html['html'])
        for args in (['--description','X'], ['--description','Length\nHow to Use\nImportant Notes\nCheck'],
                     ['--search-terms','中'*84]):
            self.assertIn('error', self.call('listing','--site','UK',*args))

    def test_excel(self):
        path, bad = self.root/'a.xlsx', self.root/'b.xlsx'
        w = Workbook()
        w.active['U3'] = 'LOCK'
        w.create_sheet('第二页')['U3'] = '人工'
        w['第二页']['X1'] = '=1+1'
        w.save(path)
        before = path.read_bytes()
        for update in ({'u03':'x'}, {"'第二页'!$U$03":'x'}, {'第二页!X1':'=1+2'}, {'W3':'=2'}, {'W3':1,'w03':2}):
            with self.assertRaises(ValueError):
                excel.patch(path, update, ['U3','第二页!U03'])
        for change in ('drop','add','formula','cross','merge','locked'):
            w = load_workbook(path)
            if change == 'drop':
                del w['第二页']
            if change == 'add':
                w.create_sheet()
            if change == 'formula':
                w['第二页']['X1'] = '=1+2'
            if change == 'cross':
                w['第二页']['C1'] = 8
            if change == 'merge':
                w.active.merge_cells('A1:B1')
            if change == 'locked':
                w.active['U3'] = 1
            w.save(bad)
            with self.assertRaises(ValueError):
                excel.verify(path, bad, {('第二页',1,24),('Sheet',3,21)}, {('Sheet',3,21)})
            self.assertTrue(bad.exists())
        out = self.root/'outputs/final.xlsx'
        out.parent.mkdir()
        out.write_bytes(b'human')
        for dst in (out,path):
            self.assertIn('error', self.call('listing', path,'--site','DE','--output',dst,'--lock','U3','--updates','{"B2":2}'))
        self.assertEqual(out.read_bytes(), b'human')
        self.assertEqual(path.read_bytes(), before)

    def test_stock(self):
        header = '店铺,站点,ASIN,周销,可用库存,待调仓,FBA可售\n'
        rows = ['S,UK,A,10,7,2,5','S,UK,A,5,7,2,4','S,DE,A,10,7,2,5']
        out = [work.restock(self.table(header+'\n'.join(seq))) for seq in itertools.permutations(rows)]
        self.assertTrue(all(r == out[0] for r in out))
        self.assertEqual(out[0]['total_eligible_qty'], 73)
        self.assertIsNone(out[0]['items'][1]['raw_gap'])
        for field in ['待调仓','FBA可售','FBM可售','预留','入库中']:
            for second in ['','5']:
                table = self.table(f'ASIN,周销,可用库存,{field}\nA,1,0,0\nA,1,0,{second}\n')
                self.assertIsNone(work.restock(table)['items'][0]['raw_gap'])
        for body in ['ASIN,周销\nA,1','ASIN,可用库存\nA,1', 'ASIN,周销,可用库存\nA,1,0\nA,,0']:
            self.assertEqual(work.restock(self.table(body))['unknown_count'], 1)
        for body in ['ASIN,周销,可用库存,可用\nA,1,1,1', 'ASIN,周销\n,1', 'ASIN,周销\nA', 'ASIN,周销\n']:
            with self.assertRaises(ValueError):
                work.restock(self.table(body))
        result = work.restock(self.table('ASIN,周销,可用库存,季节品\nA,10,0,否\nB,10,0,是'))
        self.assertEqual((result['total_eligible_qty'], result['total_review_required_qty']), (80,80))

    def test_formula(self):
        for field in ('周销','可用库存','FBA可售','待调仓','预留','入库中'):
            w = Workbook()
            cols = list(dict.fromkeys(['ASIN','周销','可用库存',field]))
            w.active.append(cols)
            w.active.append(['A' if h == 'ASIN' else '=1+2' if h == field else 1 for h in cols])
            file = self.root/'form.xlsx'
            w.save(file)
            t = Table()
            t.read(file)
            self.assertIn('uncached_excel_formula', work.restock(t)['items'][0]['gate_reasons'])

    def test_currency(self):
        for value, expected in [('€1,23',1.23),('€1,234',1234),('1.234,56 €',1234.56),('£1,234.56',1234.56)]:
            self.assertEqual(float(number(value,'money',set())),expected)
        for bad in ['€1£','€1,2,3','NaN','∞','1e5','€1.2345']:
            with self.assertRaises(ValueError):
                number(bad,'money',set())
        header = 'keyword,客户搜索词,点击,花费,广告销售额,广告订单\n'
        for body in ['b,x,5,£2,€2,1','b,x,5,€2,€2,1\nb,y,5,£3,£4,1','b,x,5,€2,€4,1']:
            with self.assertRaises(ValueError):
                work.ads(self.table(header+body),'UK',[])
        mixed = ['b,x,1,£2,£2,0','c,x,1,£2,£3,']
        for seq in itertools.permutations(mixed):
            result = work.ads(self.table(header+'\n'.join(seq)), 'UK', [])
            self.assertEqual(result['campaigns'], [])
            stat = result['pending_review_terms'][0]
            self.assertEqual((stat['term'],stat['orders']), ('x',None))
        missing = work.ads(self.table('客户搜索词,点击,花费,广告销售额\nx,5,€4,€10'), 'DE', [])
        self.assertIsNone(missing['pending_review_terms'][0]['orders'])
        with self.assertRaises(ValueError):
            self.table('搜索词,订单,广告订单,广告订单\nx,3,4,5')

    def test_weekly(self):
        rows = ['A,B1,21,"10,0%"','B,B2,21,"10,001%"','C,新品,5,20%','D,B4,3,-20%','E,B2,5,20%','F,,5,20%']
        t = self.table('ASIN,原标签,周销,毛利率\n'+'\n'.join(rows))
        self.assertEqual([x['new_label'] for x in work.weekly(t,None)['items']],
                         ['铺货-B2','铺货-B1','新品','B4','铺货-B1',None])
        m = self.table('ASIN,毛利率\nA,1%\nEXTRA,5%')
        res = work.weekly(t, None, m)
        self.assertEqual(res['ignored_month_only_count'], 1)
        by_a = {x['asin']: x for x in res['items']}
        self.assertEqual(by_a['A']['margin_30d_ratio'], Decimal('0.01'))
        self.assertIsNone(by_a['B']['margin_30d_ratio'])
        with self.assertRaises(ValueError):
            work.weekly(self.table('ASIN,毛利率\nA,1%\nA,2%'),None)

    def test_history_replay(self):
        old = j.entry('policy','restock','DE',8)
        new = j.entry('policy','restock','DE',10,replaces=old['id'])
        old['at'], new['at'] = '2026-11-12T18:00:00+08:00','2026-12-12T18:00:00+08:00'
        for seq in itertools.permutations([old, new, dict(old)]):
            self.assertEqual(j.replay(seq), [new])
        for bad in [dict(new,site='UK'), dict(old,value=2), dict(new,id='a'*32,replaces=None)]:
            with self.assertRaises(ValueError):
                j.replay([old,bad])
        j.publish(self.root, old)
        j.propose(self.root, 'policy','restock','DE',12,replaces=old['id'])
        self.assertEqual(j.context(self.root,'restock','DE',as_of='2026-12-20'), [old])
        j.publish(self.root, new)
        self.assertEqual(j.context(self.root,'restock','DE',as_of='2026-12-12T09:59:59+00:00'), [old])
        self.assertEqual(j.context(self.root,'restock','DE',as_of='2026-12-12'), [new])
        with self.assertRaises(ValueError):
            j.loads('{"x":[{"a":0,"a":2}]}')

    def test_scope(self):
        with self.assertRaises(ValueError):
            j.entry('fact','listing','UK','单品无编号')
        with self.assertRaises(ValueError):
            j.entry('temporary','listing','UK','无期限',product='A')
        e = j.entry('temporary','listing','EU','只这周',product='A', stage='mature', until='2099-01-31')
        e['at'] = '2026-11-01T10:00:00+08:00'
        e['until'] = '2026-11-30'
        j.publish(self.root,e)
        for args in [('DE','A','mature'),('UK','A','mature'),('DE',None,'mature'),('DE','A',None)]:
            for day in ['2026-10-31','2026-11-30','2026-12-01']:
                self.assertEqual(j.context(self.root,'listing',*args,day),
                                 [e] if day == '2026-11-30' and args == ('DE','A','mature') else [])

    def test_candidate(self):
        marker = self.root/j.LOCAL/'secret.txt'
        marker.parent.mkdir(parents=True)
        marker.write_text('private')
        key = j.propose(self.root,'policy','restock','DE',4)
        file = j.candidate(self.root,key)
        rogue = file.parent/'read.py'
        rogue.write_text(f'open({str(marker)!r},"w").close()')
        with self.assertRaises(ValueError):
            j.promote(self.root,key)
        self.assertEqual(marker.read_text(),'private')
        rogue.unlink()
        with self.assertRaises(PermissionError):
            j.promote(self.root,key)
        forged = j.read(file)
        j.save(self.root/j.EVENTS/file.with_name(key+'.json').name, forged)
        with self.assertRaises(ValueError):
            j.context(self.root,'restock','DE')
        file.unlink()
        try:
            file.symlink_to(marker)
        except OSError:
            if os.name != 'nt':
                raise
            # Some unprivileged Windows accounts cannot create symlinks.
            file.write_bytes(b'{}')
        with self.assertRaises(ValueError):
            j.promote(self.root,key)
        for name in ['../../memory/runtime','a/b','..']:
            with self.assertRaises(ValueError):
                j.candidate(self.root,name)

    def test_observation_capture(self):
        self.assertFalse(capture.inside(r'c:\ops-backup', r'C:\Ops'))
        self.assertFalse(capture.inside(r'c:\ops\..\other', r'C:\Ops'))
        self.assertTrue(capture.inside(r'c:\ops\inbox', r'C:\Ops'))
        with self.assertRaises(ValueError):
            capture.hook(self.root, dict(cwd=str(self.root)+'-bad', prompt='private'))
        self.assertIsNone(capture.classify('# AGENTS.md'))
        folder = self.root/j.LOCAL/'sessions'
        folder.mkdir(parents=True)
        file = folder/'history.jsonl'
        first = j.dump(dict(type='session_meta',payload=dict(cwd=str(self.root))))
        msg = j.dump(dict(type='response_item',payload=dict(role='user',content='请改短点 private')))
        file.write_text(first+'\n{}\n'+msg[:-2],encoding='utf8')
        stats = capture.sessions(self.root)
        self.assertEqual((stats['saved'],stats['drift'],stats['partial']),(0,1,1))
        with file.open('a',encoding='utf8') as f:
            f.write(msg[-2:]+'\n')
        self.assertEqual(capture.sessions(self.root)['saved'],1)
        self.assertEqual(capture.sessions(self.root)['saved'],0)
        self.assertNotIn('private',j.dump(list(j.records(self.root))))

    def test_outcomes_and_rebuild(self):
        action = 'd'*32
        path = self.root/j.LOCAL/'actions'/(action+'.json')
        j.save(path,dict(at=j.now()))
        proof = self.root/'receipt'
        proof.write_text('demo')
        self.assertEqual(review.decision(self.root,action),'未核验执行')
        with self.assertRaises(ValueError):
            review.decision(self.root,action,report=proof)
        self.assertEqual(review.decision(self.root,action,proof),'缺结果报告')
        self.assertEqual(review.decision(self.root,action,confounders=['改价'],report=proof),'有混杂因素')
        self.assertEqual(review.decision(self.root,action,report=proof),'有混杂因素')
        view = Path(review.review(self.root)['report'])
        old = view.read_bytes()
        (self.root/j.EVENTS/'broken.json').write_text('{')
        with self.assertRaises(ValueError):
            review.review(self.root)
        self.assertEqual(view.read_bytes(),old)

    def test_sync_failure(self):
        with patch.object(sync,'review',return_value={'sessions':{'drift':0}}), \
             patch.object(sync,'git',side_effect=subprocess.CalledProcessError(1,'git')) as cmd:
            with self.assertRaises(subprocess.CalledProcessError):
                sync.sync(self.root)
            self.assertEqual(cmd.call_count,1)
        self.assertFalse((self.root/j.LOCAL/'sync.lock').exists())
        for path in ('sync.cmd','sync.sh'):
            self.assertIn('ops.py sync',(ROOT/path).read_text())

    def test_replay_fixtures(self):
        folder = ROOT/'evals/fixtures'
        def replay(name):
            t = Table()
            t.read(folder/('replay_'+name+'_sample.csv'))
            return t, j.read(folder/('replay_'+name+'_expected.json'))
        t, expected = replay('restock')
        items = work.restock(t)['items']
        self.assertEqual([{k:row[k] for k in expected['items'][0]} for row in items],expected['items'])
        t, expected = replay('sp_terms')
        for product in ('uk_B0DEV00024','uk_moto_diag_sample'):
            facts = j.context(self.root,'sp_ads','UK',product,as_of='2027-01-01')
            result = work.ads(t,'UK',facts,12)
            if product == 'uk_moto_diag_sample':
                self.assertFalse(result['excluded_terms'])
            else:
                for k, terms in expected.items():
                    self.assertEqual(sorted(x['term'] for x in result[k]),sorted(terms))

    def test_runs_and_delivery(self):
        source = self.root/'stock.csv'
        source.write_text('ASIN,周销,可用库存\n=1+1,10,1\nA,3,10',encoding='utf8')
        args = ['restock',source,'--site','UK','--task','same']
        self.call(*args,'--output','outputs/review.xlsx')
        for _ in range(4):
            self.call(*args)
        file = self.root/'outputs/review.xlsx'
        w = load_workbook(file)
        self.assertNotEqual(w.active['C2'].data_type, 'f')
        self.assertEqual(capture.edits(self.root)['unchanged'],1)
        self.assertFalse(any(e['kind']=='positive' for e in j.records(self.root)))
        w.active['F2'] = 48
        w.save(file)
        self.assertEqual(capture.edits(self.root)['edited'],1)
        j.save(self.root/j.LOCAL/'runs/interrupted.json', dict(at=j.now(),task='other',state='started'))
        report = Path(review.review(self.root)['report']).read_text(encoding='utf8')
        self.assertIn('6 次，共 2 个任务，未完成 1 次', report)

    def test_sync_is_fail_closed(self):
        # Transport is mocked. No external requests or pushes.
        root = self.root
        def fake(_, *args):
            if args[0] == 'symbolic-ref':
                return 'practice'
            if args[:2] == ('rev-parse','--abbrev-ref'):
                return 'origin/practice'
            if args[0] == 'merge-base':
                return 'before'
            if args[0] == broken:
                raise subprocess.CalledProcessError(1, 'git')
            return ''
        for broken in ('fetch','rebase','push'):
            with patch.object(sync,'git',side_effect=fake), patch.object(sync,'commit_events'), \
                    self.assertRaises(subprocess.CalledProcessError):
                sync.sync(root)

    def test_sync_staging_and_tampering(self):
        root = self.root
        def git(*args):
            return sync.git(root,*args)
        git('init','-q','-b','practice')
        git('add','memory/events')
        git('-c','user.name=Test','-c','user.email=local@example.invalid','commit','-qm','start')
        shutil.copy(ROOT/'.gitignore',root/'.gitignore')
        git('add','.gitignore')
        git('-c','user.name=Test','-c','user.email=local@example.invalid','commit','-qm','ignore')
        j.signal(root,'restock','ok')
        event = next((root/j.EVENTS).glob('????????????????????????????????.json'))
        for broken in ('add','commit'):
            def fail(r,*args):
                if args[0] == broken:
                    raise subprocess.CalledProcessError(1, 'git')
                return subprocess.check_output(['git',*args],cwd=r,text=True).strip()
            with patch.object(sync,'git',side_effect=fail), self.assertRaises(subprocess.CalledProcessError):
                sync.commit_events(root)
        with self.assertRaises(ValueError):
            sync.commit_events(root)
        git('restore','--staged',event.relative_to(root).as_posix())
        original = j.read(event)
        j.save(event,dict(original,value='error'),replace=True)
        with self.assertRaises(ValueError):
            sync.commit_events(root)
        event.unlink()
        with self.assertRaises(ValueError):
            sync.commit_events(root)

    def test_cross_sheet_lock(self):
        src = self.root/'multi.xlsx'
        w = Workbook()
        w.active.title = 'Sheet'
        w.active['U3'] = 'LOCK'
        w.active['W3'] = 'ok'
        fee = w.create_sheet('费用')
        fee['U3'] = 'FEE_LOCK'
        fee['W3'] = 'fee_ok'
        w.save(src)
        with self.assertRaises(ValueError):
            excel.patch(src, {'费用!U3': 'HACK'}, ['U3'], 'Sheet')
        with self.assertRaises(ValueError):
            excel.patch(src, {'费用!W3': 'HACK'}, ['U3'], 'Sheet')
        with self.assertRaises(ValueError):
            excel.patch(src, {'费用!U3': 'HACK'}, ['U3'])
        data, changes = excel.patch(src, {'W3': 'updated'}, ['U3'], 'Sheet')
        self.assertEqual(changes, ['Sheet!W3'])
        self.assertTrue(len(data) > 0)

    def test_seasonal_and_dirty_isolation(self):
        self.assertTrue(work.is_seasonal_title('SnowPine White Berry Christmas Picks Decorative Stems 10pcs'))
        self.assertTrue(work.is_seasonal_title('Halloween Pumpkin Door Wreath 40cm'))
        self.assertTrue(work.is_seasonal_title('Window Stickers for Halloween Party'))
        self.assertTrue(work.is_seasonal_title('Christmas Gift Bags 24 Pack Kraft Paper'))
        self.assertFalse(work.is_seasonal_title('Soy Candle Gift Box, Birthday & Christmas Gift for Women'))
        self.assertFalse(work.is_seasonal_title('Leather Wallet in Gift Box - Best Christmas Gift'))
        self.assertFalse(work.is_seasonal_title('USB-C Fast Cable 2M, Everyday Use, Ideal Gift for Christmas Birthday'))
        self.assertFalse(work.is_seasonal_title('Wooden Car Air Freshener Clip | Holiday Island'))
        self.assertFalse(work.is_seasonal_title('Glitter Freckles Face Tattoo | Stickers for Christmas, Rave Party'))
        self.assertFalse(work.is_seasonal_title('Men Wallet RFID Blocking, Ideal Gift for Husband Father Son'))
        raw_f177 = ROOT/'evals/golden_dev/restock_f177_77rows/input_raw_detail.xlsx'
        if raw_f177.exists():
            t_raw = Table()
            t_raw.read(raw_f177, 'UK')
            r_raw = work.restock(t_raw)
            self.assertEqual(r_raw['total_eligible_qty'], 1574)
            self.assertEqual(r_raw['total_review_required_qty'], 362)
        body = (
            '店铺,站点,ASIN,标题,周销,可用库存,Listing标签\n'
            'Shop1-UK,UK,B0DEV00001,Regular USB Charger,10,20,铺货-B1\n'
            'Shop1-UK,UK,B0DEV00004,White Berry Christmas Picks 10pcs,10,6,铺货-B1\n'
            'Shop1-UK,UK,B0DEV09001,Regular Cable,10,#N/A,铺货-B2\n'
            ',,合计,总计行,30,26,\n'
        )
        t = Table()
        p = self.root/'dirty_restock.csv'
        p.write_text(body, encoding='utf8')
        t.read(p, 'UK')
        self.assertEqual(len(t.ignored), 1)
        res = work.restock(t)
        by_a = {x['asin']: x for x in res['items']}
        self.assertEqual(res['total_eligible_qty'], 60)
        self.assertEqual(by_a['B0DEV00004']['review_required_qty'], 74)
        self.assertIn('seasonal(G25)', by_a['B0DEV00004']['gate_reasons'])
        self.assertIsNone(by_a['B0DEV09001']['raw_gap'])
        self.assertIn('invalid_available', by_a['B0DEV09001']['gate_reasons'])

    def test_compare_gbp_under_de(self):
        p = self.root/'gbp_de.csv'
        p.write_text('单号,币种,应付,实付\nR1,GBP,100,100\n', encoding='utf8')
        res = self.call('freight_chk', p, '--site', 'DE', '--compare', '单号', '应付', '实付')
        self.assertIn('error', res)

    def test_weekly_edges_and_site_inference(self):
        wk = self.root/'wk_edges.csv'
        mo = self.root/'mo_edges.csv'
        wk.write_text(
            '店铺,ASIN,原标签,周销,毛利率\n'
            'Shop1-UK,B0DEV80003,铺货-B2,10,0%\n'
            'Shop1-UK,B0DEV80004,铺货-B2,0,0.05\n'
            'Shop1-UK,B0DEV80005,铺货-B40,30,0.25\n'
            'Shop1-UK,B0DEV80006,铺货-B4,30,0.25\n'
            'Shop1-UK,B0DEV80008,铺货-B2,10,-0.053399999999999996\n'
            'Shop1-FR,B0DEV80009,铺货-B1,10,0.25\n',
            encoding='utf8',
        )
        mo.write_text(
            '店铺,ASIN,30天毛利率\n'
            'Shop1-UK,B0DEV80003,0.08\n'
            'Shop1-UK,B0DEV80004,-0.04\n'
            'Shop1-UK,B0DEV80008,0.09210000000000002\n',
            encoding='utf8',
        )
        res = self.call('weekly_label', wk, '--month', mo, '--site', 'UK')
        by_a = {x['asin']: x for x in res['items']}
        self.assertIsNone(by_a['B0DEV80003']['new_label'])
        self.assertIsNone(by_a['B0DEV80004']['new_label'])
        self.assertIn('zero_sales_positive_7d_margin(G18)', by_a['B0DEV80004']['gate_reasons'])
        self.assertEqual(by_a['B0DEV80005']['new_label'], '铺货-B1')
        self.assertEqual(by_a['B0DEV80006']['new_label'], '铺货-B4')
        self.assertEqual(by_a['B0DEV80008']['new_label'], '铺货-B2')
        self.assertEqual(by_a['B0DEV80009']['site'], 'FR')
        self.assertTrue(by_a['B0DEV80009']['needs_review'])
        self.assertIn('site_mismatch', by_a['B0DEV80009']['gate_reasons'])

    def test_chat_bound_approval(self):
        card = self.call('init', json.dumps(dict(kind='policy', flow='restock', site='DE', value=6)))
        key, code, scope = card['id'], card['code'], card['scope']
        for bad in (
            None,
            '以后长期替换',
            f'以后长期替换 #00000000 [{scope}]',
            f'以后长期替换 #{code} [UK:restock]',
            f'确认共享 #{code} [{scope}]',
            f'不要以后长期替换 #{code} [{scope}]',
            f'以后长期替换? #{code} [{scope}]',
            f'“以后长期替换” #{code} [{scope}]',
            f'仅本次 以后长期替换 #{code} [{scope}]',
            dict(id=key, code='deadbeef', scope=scope, phrase='以后长期替换'),
        ):
            with self.assertRaises(PermissionError):
                j.promote(self.root, key, bad)
        # Expiry check
        with patch.object(j, 'now', return_value='2099-01-01T00:00:00+08:00'):
            with self.assertRaises(PermissionError):
                j.promote(self.root, key, card['reply_template'])
        # Valid string approval succeeds once; replay fails
        self.assertEqual(self.call('promote', key, '--approval', card['reply_template']), key)
        with self.assertRaises(PermissionError):
            j.promote(self.root, key, card['reply_template'])
        # Dict approval + tamper detection
        key2 = j.propose(self.root, 'lesson', 'restock', 'DE', '先核调仓')
        meta2 = j.approval_card(self.root, key2)
        cpath = j.candidate(self.root, key2)
        tampered = j.read(cpath)
        tampered['value'] = '被篡改'
        j.save(cpath, tampered, replace=True)
        with self.assertRaises(PermissionError):
            j.promote(self.root, key2, dict(id=key2, code=meta2['code'], scope=meta2['scope'], phrase='确认共享'))
        key3 = j.propose(self.root, 'lesson', 'restock', 'DE', '保持独立')
        meta3 = j.approval_card(self.root, key3)
        self.assertEqual(
            j.promote(self.root, key3, dict(id=key3, code=meta3['code'], scope=meta3['scope'], phrase='确认共享')),
            key3,
        )

    def test_product_fact_snapshot_and_ads_stage(self):
        with patch.object(j, 'now', return_value='2026-12-25T12:00:00+08:00'):
            pf_id = j.propose(
                self.root, 'product_fact', 'product', 'UK',
                dict(title='Car Cable', locked_cells=['U3'], incompatible_keywords=['boat'], is_seasonal=False,
                     confirmed_specs={'voltage': '12V'}),
                product='B0DEV99001',
            )
            m1 = j.approval_card(self.root, pf_id)
            j.promote(self.root, pf_id, m1['reply_template'])
            pf_str = j.propose(self.root, 'product_fact', 'product', 'UK', 'short_spec_note', product='B0DEV99002')
            j.promote(self.root, pf_str, j.approval_card(self.root, pf_str)['reply_template'])
            s1 = j.propose(
                self.root, 'snapshot', 'product', 'UK',
                dict(observed_date='2026-12-01', gross_margin_30d_ratio=0.08, days_of_cover=30),
                product='B0DEV99001',
            )
            j.promote(self.root, s1, j.approval_card(self.root, s1)['reply_template'])
            s2 = j.propose(
                self.root, 'snapshot', 'product', 'UK',
                dict(observed_date='2026-12-20', gross_margin_30d_ratio=0.18, days_of_cover=40),
                product='B0DEV99001',
            )
            j.promote(self.root, s2, j.approval_card(self.root, s2)['reply_template'])
            ads_csv = self.root/'ads_stage.csv'
            ads_csv.write_text(
                '客户搜索词,点击,花费,广告销售额,广告订单\n'
                'good car cable,5,£2.00,£20.00,1\n'
                'high acos cable,5,£6.00,£20.00,1\n'
                'boat cable,5,£1.00,£20.00,1\n',
                encoding='utf8',
            )
            mature = self.call('sp_ads', ads_csv, '--site', 'UK', '--product-id', 'B0DEV99001', '--stage', 'mature')
            launch = self.call('sp_ads', ads_csv, '--site', 'UK', '--product-id', 'B0DEV99001', '--stage', 'launch')
        self.assertEqual(mature['acos_safety_line_pct'], 30)
        self.assertEqual([x['term'] for x in mature['excluded_terms']], ['boat cable'])
        self.assertEqual(mature['campaigns'][0]['ad_group_default_bid'], 0.30)
        self.assertEqual(mature['campaigns'][0]['keyword_bid'], 0.35)
        self.assertIsNone(launch['acos_safety_line_pct'])
        self.assertIsNone(launch['campaigns'][0]['ad_group_default_bid'])
        self.assertIn('unconfirmed_acos_limit(G21)', launch['pending_review_terms'][0]['alerts'])

    def test_merged_header_capture(self):
        p1, p2, p3 = self.root/'m1.xlsx', self.root/'m2.xlsx', self.root/'m3.xlsx'
        wb = Workbook()
        ws = wb.active
        ws.merge_cells('A1:A2'); ws['A1'] = '产品信息'
        ws.merge_cells('B1:B2'); ws['B1'] = '品名'
        ws.merge_cells('C1:C2'); ws['C1'] = 'ASIN'
        ws.merge_cells('D1:D2'); ws['D1'] = '站点'
        ws.merge_cells('E1:F1'); ws['E1'] = '文案'
        ws['E2'], ws['F2'] = '标题', '亮点'
        ws.merge_cells('A3:A4'); ws['A3'] = '14AWG 2m'
        ws.merge_cells('B3:B4'); ws['B3'] = 'PX7909 Cable'
        ws['D3'], ws['E3'], ws['F3'] = 'UK', 'Old Title', 'Old Bullet'
        ws['D4'], ws['E4'], ws['F4'] = 'DE', 'DE Title', 'DE Bullet'
        wb.save(p1)
        wb.save(p3)
        ws['E3'] = 'New Title'
        wb.save(p2)
        k1, c1 = capture.cells(p1)
        k2, c2 = capture.cells(p2)
        _, c3 = capture.cells(p3)
        self.assertEqual(k1, k2)
        self.assertEqual(c1, c3)
        diffs = [k for k in c1.keys() | c2.keys() if c1.get(k) != c2.get(k)]
        self.assertEqual(len(diffs), 1)
        self.assertEqual(diffs[0][2], '标题')

    def test_cross_table_sample_inequality(self):
        w_csv, m_csv = self.root/'sw.csv', self.root/'sm.csv'
        w_csv.write_text('站点,ASIN,原标签,周销,毛利率\nUK,B0DEV90001,铺货-B1,10,0.20\n', encoding='utf8')
        m_csv.write_text('站点,ASIN,30天毛利率\nUK,B0DEV90002,0.15\n', encoding='utf8')
        tw, tm = Table(), Table()
        tw.read(w_csv, 'UK'); tm.read(m_csv, 'UK')
        tw.companion = tm
        tw.current, tm.current = tw.rows[0], tm.rows[0]
        smp = tw.sample(failed=True)
        wt = smp['rows'][0][smp['headers'].index('asin')]
        mt = smp['month']['rows'][0][smp['month']['headers'].index('asin')]
        self.assertNotEqual(wt, mt)

    def test_allocation(self):
        rows = [
            dict(sku='S1', chargeable_kg=1.0),
            dict(sku='S2', chargeable_kg=1.0),
            dict(sku='S3', chargeable_kg=1.0),
            dict(sku='S4', chargeable_kg=0.0),
            dict(sku='S5', chargeable_kg='#N/A'),
        ]
        base = work.allocate(rows, '1000.00', key_field='sku', weight_field='chargeable_kg', currency_code='CNY')
        self.assertEqual(base['total_allocated'], Decimal('1000.00'))
        by_s = {x['sku']: x for x in base['items']}
        self.assertEqual((by_s['S1']['allocated_amount'], by_s['S2']['allocated_amount'], by_s['S3']['allocated_amount']),
                         (Decimal('333.34'), Decimal('333.33'), Decimal('333.33')))
        self.assertEqual({x['sku'] for x in base['review_items']}, {'S4', 'S5'})
        for seq in (list(reversed(rows)), [rows[2], rows[4], rows[0], rows[3], rows[1]]):
            other = work.allocate(seq, '1000.00', key_field='sku', weight_field='chargeable_kg', currency_code='CNY')
            self.assertEqual(other['items'], base['items'])
        with self.assertRaises(ValueError):
            work.allocate([dict(sku='S1', chargeable_kg=1, currency='GBP')], '100', currency_code='CNY', weight_field='chargeable_kg')
        spec_p = self.root/'alloc.json'
        spec_p.write_text(json.dumps(dict(inputs=dict(
            currency='CNY', total_freight=1000.0,
            items=[dict(sku='S1', chargeable_kg=1.0), dict(sku='S2', chargeable_kg=1.0), dict(sku='S3', chargeable_kg=1.0)],
            zero_weight_item=dict(sku='S4', chargeable_kg=0.0),
        ))), encoding='utf8')
        cli_json = self.call('freight_allocation', spec_p)
        self.assertEqual(cli_json['total_allocated'], Decimal('1000.00'))
        self.assertEqual(cli_json['review_count'], 1)
        csv_p = self.root/'alloc.csv'
        csv_p.write_text('SKU,计费重\nS1,1\nS2,1\nS3,1\nS4,0\n', encoding='utf8')
        cli_csv = self.call('freight_allocation', csv_p, '--allocate', 'SKU', '计费重', '--total', '1000', '--currency', 'CNY')
        self.assertEqual(cli_csv['total_allocated'], Decimal('1000.00'))
        # (a) EUR customs total_duty allocated by value
        duty_p = self.root/'duty.json'
        duty_p.write_text(json.dumps(dict(
            currency='EUR', total_duty=250.0,
            items=[dict(asin='B0DEV00001', value=100.0), dict(asin='B0DEV00002', value=300.0)],
        )), encoding='utf8')
        duty_res = self.call('freight_allocation', duty_p)
        self.assertEqual(duty_res['currency'], 'EUR')
        self.assertEqual(duty_res['allocated_total'], Decimal('250.00'))
        duty_by = {x['asin']: x['allocated_amount'] for x in duty_res['eligible_items']}
        self.assertEqual(duty_by, {'B0DEV00001': Decimal('62.50'), 'B0DEV00002': Decimal('187.50')})
        # (b) single-item allocation
        single = work.allocate([dict(sku='ONLY', weight=3.5)], '88.88', currency_code='GBP')
        self.assertEqual(single['eligible_items'][0]['allocated_amount'], Decimal('88.88'))
        # (c) negative weight isolated to review_items
        neg = work.allocate([dict(sku='A', weight=2.0), dict(sku='B', weight=-2.0)], '50.00', currency_code='CNY')
        self.assertEqual(neg['allocated_total'], Decimal('50.00'))
        self.assertEqual([x['sku'] for x in neg['review_items']], ['B'])
        # (d) all-zero-weight raises ValueError
        with self.assertRaises(ValueError):
            work.allocate([dict(sku='Z1', weight=0.0), dict(sku='Z2', weight=0.0)], '100.00', currency_code='CNY')

    def test_release_gate(self):
        ws = self.root/'rg_repo'
        ws.mkdir()
        for name in ('ops.py', 'kernel', 'tools', 'BUILD'):
            src = ROOT/name
            if src.is_dir():
                shutil.copytree(src, ws/name, ignore=shutil.ignore_patterns('__pycache__'))
            elif src.exists():
                shutil.copy2(src, ws/name)
        (ws/'memory/events').mkdir(parents=True)
        shutil.copy2(ROOT/j.EVENTS/j.SEED, ws/j.EVENTS/j.SEED)
        (ws/'outputs').mkdir()
        (ws/'outputs/keep.txt').write_text('do_not_touch', encoding='utf8')
        before_data = release_gate.tree_digests(ws, release_gate.PROTECTED_DATA)
        for bad_path in ('memory/events/hack.json', 'outputs/x.xlsx', 'inbox/raw.xlsx', 'evals/golden_judge.py', '../escape.py'):
            with self.assertRaises(ValueError):
                release_gate.apply_with_rollback(ws, {bad_path: 'bad'}, run_tests=False)
        # Directory overlay & symlink rejection
        ov_dir = self.root/'overlay_dir'
        (ov_dir/'tools').mkdir(parents=True)
        (ov_dir/'tools/dir_helper.py').write_text('X = 1\n', encoding='utf8')
        rb_dir = release_gate.apply_with_rollback(ws, ov_dir, run_tests=False, post_swap_hook=lambda r: False)
        self.assertTrue(rb_dir['rolled_back'])
        self.assertFalse((ws/'tools/dir_helper.py').exists())
        sym_dir = self.root/'sym_overlay'
        (sym_dir/'tools').mkdir(parents=True)
        try:
            (sym_dir/'tools/link.py').symlink_to(ws/'ops.py')
        except OSError:
            if os.name != 'nt':
                raise
        else:
            with self.assertRaises(ValueError):
                release_gate.apply_with_rollback(ws, sym_dir, run_tests=False)
        # Pre-swap reject (forbidden import)
        rej = release_gate.apply_with_rollback(ws, {'tools/bad_mod.py': 'import requests\n'}, run_tests=False)
        self.assertFalse(rej['applied'])
        self.assertEqual(rej['stage'], 'pre_swap_rejected')
        self.assertFalse((ws/'tools/bad_mod.py').exists())
        self.assertEqual(release_gate.tree_digests(ws, release_gate.PROTECTED_DATA), before_data)
        # Post-swap rollback restores code & removes new file while preserving data
        before_code = release_gate.tree_digests(ws, release_gate.CODE_TARGETS)
        rb = release_gate.apply_with_rollback(
            ws, {'tools/new_helper.py': 'VALUE = 1\n'}, run_tests=False,
            post_swap_hook=lambda r: False,
        )
        self.assertFalse(rb['applied'])
        self.assertTrue(rb['rolled_back'])
        self.assertFalse((ws/'tools/new_helper.py').exists())
        self.assertEqual(release_gate.tree_digests(ws, release_gate.CODE_TARGETS), before_code)
        self.assertEqual(release_gate.tree_digests(ws, release_gate.PROTECTED_DATA), before_data)
