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

from openpyxl import Workbook, load_workbook
from kernel import excel, journal as j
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
        with self.assertRaises(ValueError):
            work.weekly(t,None,self.table('ASIN,毛利率\nA,1%'))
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
        with patch('sys.stdin.isatty',return_value=False), self.assertRaises(PermissionError):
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
        for product in ('uk_B0H6J67Z82','uk_moto_diag_sample'):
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
