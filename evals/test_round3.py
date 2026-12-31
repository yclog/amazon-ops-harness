"""Round 3 synthetic boundary tests. Never use the operational journal."""
import os
import shutil
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import ops
from kernel import excel, journal as j, release_gate as gate
from tools import evidence, sync, work
from tools.tables import Table, number

ROOT = Path(__file__).resolve().parents[1]


@patch.dict(os.environ, OPS_SESSIONS='')
class RoundThree(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root/j.EVENTS).mkdir(parents=True)
        shutil.copy(ROOT/j.EVENTS/j.SEED, self.root/j.EVENTS)

    def call(self, *args):
        with patch.object(sys, 'argv', ['ops.py', *map(str,args)]):
            return ops.main(self.root)

    def file(self, name, body):
        source = self.root/name
        source.write_text(body, encoding='utf8')
        return source

    def test_banner_and_keys(self):
        path = self.file('stock.csv', '销量报表\n单位：件\n\n店铺,ASIN,周销,可用库存\nSum,A,5,4\nSum,#N/A,10,0\n,,合计,4')
        with self.assertRaises(ValueError):
            Table().read(path)
        path = self.file('stock.csv', '销量报表\n单位：件\n\n店铺,ASIN,周销,可用库存\nSum,A,5,4\nSum,#N/A,10,0\n,合计,15,4')
        for extra in ([],['--header-row','4']):
            result = self.call('restock', path, '--site','DE', *extra)
            self.assertEqual(result['total_eligible_qty'],36)
            self.assertEqual(result['unknown_count'],1)
        self.assertIn('error',self.call('restock', path, '--site','DE','--header-row','1'))

    def test_weekly_edges(self):
        w = self.file('w.csv','ASIN,原标签,周销,毛利率\nA,#N/A,10,30%\nB,非新品,10,30%\nC,B2,0,0')
        m = self.file('m.csv','ASIN,30天毛利率\nB,#N/A\nC,0')
        rows = self.call('weekly_label',w,'--month',m,'--site','UK')['items']
        self.assertEqual([r['new_label'] for r in rows],[None,'铺货-B1',None])
        self.assertIn('G18',str(rows[-1]['gate_reasons']))

    def test_reproduce_without_source(self):
        w = self.file('private.csv','ASIN,原标签,周销,毛利率\nprivateone,B1,5,-5%')
        m = self.file('private2.csv','ASIN,30天毛利率\nprivatetwo,25%')
        out = self.call('weekly_label',w,'--month',m,'--site','UK')
        sample = j.read(self.root/out['sample'])
        self.assertEqual((sample['rows'][0][0],sample['month']['rows'][0][0]), ('K1','K2'))
        peer = self.root/'peer'
        (peer/j.EVENTS).mkdir(parents=True)
        shutil.copy(self.root/j.EVENTS/j.SEED,peer/j.EVENTS)
        for event in j.records(self.root):
            self.assertNotIn('private',j.dump(event))
            j.publish(peer,event)
        self.assertFalse((peer/j.LOCAL/'samples').exists())
        replay = evidence.reproduce(peer,out['evidence_id'])
        self.assertEqual((replay['week_only'],replay['month_only']),(1,1))
        self.assertEqual((replay['evidence']['week'][0]['asin'],replay['evidence']['month'][0]['asin']), ('K1','K2'))
        self.assertLess((peer/j.EVENTS/(out['evidence_id']+'.json')).stat().st_size,4096)
        self.assertEqual(replay['result']['review_count'],1)
        self.assertFalse(any(e['kind']=='evidence' for e in j.context(peer,'weekly_label','UK')))
        self.assertIn(out['evidence_id'],self.call('review','--days',1)['evidence'])
        self.assertEqual(self.call('reproduce',out['evidence_id'])['month_only'],1)
        for v in (dict(type='edit',state='many',raw='secret'),dict(type='run',state='review',week=[{'asin':'raw'}],month=[]),
                  dict(type='run',state='review',week=[{'path':'K1'}],month=[])):
            with self.assertRaises(ValueError):
                j.entry('evidence','restock','UK',v)

    def test_equal_keys_errors_and_evidence_limits(self):
        week, month = Table(), Table()
        week.read(self.file('w.csv','店铺,ASIN,原标签,周销,毛利率\nS,A,B2,1,-10%'))
        month.read(self.file('m.csv','店铺,ASIN,30天毛利率\nS,A,20%\nS,B,5%'))
        work.weekly(week,None,month)
        for failed in (False,True):
            sample = week.sample(failed)
            part = sample['month']
            self.assertEqual({r[1] for r in part['rows']},{'K1','K2'})
            shared = evidence.from_run({'state':'error' if failed else 'review'},sample)
            self.assertEqual(shared['week'][0]['asin'],'K1')
            self.assertEqual({r['asin'] for r in shared['month']},{'K1','K2'})
        forged = dict(type='run',state='review',week=[{field:'negative' for field in evidence.FIELDS}]*6,month=[])
        forged['month'] = forged['week']
        with self.assertRaises(ValueError):
            j.entry('evidence','weekly_label','UK',forged)
        self.assertEqual(evidence.from_edit({'changes':[{'before':'private'}]*8}),{'type':'edit','state':'many'})
        self.assertEqual(evidence.from_outcome({'receipt':'path','confounders':['raw']}),{'type':'outcome','state':'confounded'})

    def test_approval_and_resume(self):
        key = j.propose(self.root,'policy','restock','DE',5)
        meta = j.approval_card(self.root,key)
        self.assertEqual(meta['scope'],'site=DE|flow=restock|product=|stage=')
        self.assertEqual((meta['before'],meta['after']),(8,5))
        for bad in [meta['reply_template'].replace('#'+meta['code'],key),meta['reply_template']+' #'+meta['code'],
                    dict(id=key,phrase=meta['required_phrase'],scope=meta['scope'])]:
            with self.assertRaises(PermissionError):
                j.promote(self.root,key,bad)
        for at in [meta['expires_at'],(j.cutoff(meta['issued_at'])-j.timedelta(seconds=1)).isoformat()]:
            with patch.object(j,'now',return_value=at),self.assertRaises(PermissionError):
                j.promote(self.root,key,meta['reply_template'])
        original = j.publish
        def interrupted(root,event):
            original(root,event)
            raise OSError('interrupted')
        with patch.object(j,'publish',side_effect=interrupted),self.assertRaises(OSError):
            j.promote(self.root,key,meta['reply_template'])
        self.assertEqual(j.approval_card(self.root,key)['state'],'prepared')
        j.promote(self.root,key,meta['reply_template'])
        self.assertEqual(j.approval_card(self.root,key)['state'],'completed')
        self.assertEqual(len(list(j.records(self.root))),1)

    def test_scope_and_locks(self):
        for value in [dict(primary_site='DE'),dict(product_id='other'), dict(lifecycle_stage='launch'),
                      dict(locked_cells=['XFE1']),dict(locked_cells=['U0']),dict(locked_cells=['XFD1048577'])]:
            with self.assertRaises(ValueError):
                j.entry('product_fact','product','UK',value,product='item',stage='mature')
        with self.assertRaises(ValueError):
            j.entry('snapshot','product','UK',dict(observed_date='2099-01-01'),product='item')
        for bad in ['电话 1 3 8 0 0 1 3 8 0 0 0','客户姓名 张某','secret details']:
            self.assertFalse(j.short(bad))

    def test_quotes_compare_allocation(self):
        p = self.file('p.csv','ASIN,报价\nA,0\nB,1\nC,')
        self.assertEqual([r['eligible'] for r in self.call('selection',p,'--site','UK')['items']],[None,True,None])
        b = self.file('b.csv','店铺,单号,应付,实付\nSum,ab,1,2\nS,c,#N/A,3')
        items = self.call('bill',b,'--site','UK','--compare','单号','应付','实付')['items']
        self.assertEqual({r['ref']:r['delta'] for r in items},{'ab':1,'c':None})
        with self.assertRaises(ValueError):
            number('0,500','decimal')
        rows = [dict(sku='A',weight='0,500'),dict(sku='B',weight=2)]
        self.assertTrue(work.allocate(rows,'10')['provisional'])
        for dirty in [[dict(r,site=x) for r,x in zip(rows,['UK','DE'])],[dict(r,qty=1) for r in rows]]:
            p = self.file('a.json',j.dump(dict(items=dirty,total=10)))
            self.assertIn('error',self.call('freight_allocation',p))
        p = self.file('custom.json', j.dump(dict(items=[{'私有编号':'12345','基数':0}],total=10)))
        sample = j.read(self.root/self.call('freight_allocation',p,'--allocate','私有编号','基数')['sample'])
        self.assertNotIn('12345',j.dump(sample))
        self.assertNotIn('私有编号',j.dump(sample))

    def test_seasonal_fact_and_stock_parts(self):
        j.publish(self.root,j.entry('product_fact','product','DE',dict(is_seasonal=True),product='A'))
        p = self.file('s.csv','ASIN,周销,前周销量,可用库存,FBA可售\nA,5,4,8,5\nB,10,1,100,80')
        a,b = self.call('restock',p,'--site','DE')['items']
        self.assertEqual(a['review_required_qty'],32)
        self.assertEqual(b['raw_gap'],0)
        self.assertIn('sales_spike',b['gate_reasons'])

    def test_ads_stage_and_serials(self):
        header = 'ASIN,客户搜索词,点击,花费,广告销售额,广告订单\n'
        p = self.file('a.csv',header+'A,boat,5,1,10,1\nA,boathouse,5,1,10,1\nA,#N/A,2,1,8,1\nA,empty,0,0,0,0')
        old = self.file('old.csv','ASIN,广告活动\nA,SP-BROAD-21\nA,SP-EXACT-22')
        j.publish(self.root,j.entry('product_fact','product','UK',dict(incompatible_keywords=['boat']),product='A'))
        single = self.call('sp_ads',p,'--site','UK','--margin','12','--existing',old)
        self.assertEqual(single['stage_status'],'unconfirmed_assumed_mature')
        self.assertEqual([c['campaign_name'] for c in single['campaigns']],['SP-BROAD-23','SP-EXACT-24'])
        self.assertEqual([x['term'] for x in single['eligible_terms']],['boathouse'])
        self.assertEqual(len(single['pending_review_terms']),2)
        src = self.file('two.csv',header.strip()+',阶段\nA,boat,2,1,10,1,mature\nA,car,2,1,10,1,mature\nB,boat,2,1,10,1,launch')
        j.publish(self.root,j.entry('snapshot','product','UK',dict(observed_date=j.now()[:10],gross_margin_30d_ratio=.08),product='A'))
        a,b = self.call('sp_ads',src,'--site','UK','--margin','18','--stage','mature')['groups']
        self.assertEqual(a['acos_safety_line_pct'],20)
        self.assertEqual(b['eligible_terms'][0]['term'],'boat')
        self.assertIsNone(b['acos_safety_line_pct'])
        self.assertIsNone(b['campaigns'][0]['keyword_bid'])
        high = self.file('high.csv',header+'A,high,2,9,10,1')
        self.assertIn('unconfirmed_acos_limit(G21)',self.call('sp_ads',high,'--site','DE')['pending_review_terms'][0]['alerts'])

    def test_incoming_schema_and_intermediate_commits(self):
        event = j.entry('evidence','sp_ads','UK',{'type':'edit','state':'one'})
        name = 'memory/events/'+event['id']+'.json'
        def git(root,*args):
            if args[0] == 'rev-list':
                return 'rev parent' if '--parents' in args else 'rev'
            if args[0] == 'diff-tree':
                return 'A\t'+name
            if args[0] == 'ls-tree':
                return '100644 blob oid\t'+name
            if args[0] == 'cat-file':
                return str(len((j.dump(event)+'\n').encode()))
            if args[0] == 'show':
                return j.dump(event)
            return 'A\t'+name
        with patch.object(sync,'git',side_effect=git):
            sync._incoming(self.root,'before','after')
            event['value']['text'] = 'bad'
            with self.assertRaises(ValueError):
                sync._incoming(self.root,'before','after')
            name = 'ops.py'
            with self.assertRaises(ValueError):
                sync._incoming(self.root,'before','after')

    def test_incoming_requires_event_only(self):
        def git(root,*args):
            return {'rev-list':'','diff':'A\ttools/injected.py'}[args[0]]
        with patch.object(sync,'git',side_effect=git),self.assertRaises(ValueError):
            sync._incoming(self.root,'base','tip')

    def test_stage_and_recovery(self):
        for name in ('evals/test_safety.py','.agents/skills/a/SKILL.md','.gitignore','tools/nested/x.py',
                     'inbox/x.py','tools/Demo.py','MEMORY/events/file','TOOLS/helper.py'):
            with self.assertRaises(ValueError):
                gate.stage_workspace(ROOT,{name:'bad'},self.root/'bad')
        ws = gate.stage_workspace(ROOT,{},self.root/'ws')
        j.signal(ws,'restock','review')
        stage = gate.stage_workspace(ws,{},self.root/'stage')
        self.assertEqual([f.name for f in (stage/j.EVENTS).iterdir()],[j.SEED])
        for name in ('sync.sh','sync.cmd','memory/open_questions.md'):
            self.assertTrue((stage/name).is_file())
        self.assertTrue(gate.validate_stage(stage,run_tests=False)['ok'])
        manifest = j.read(stage/'evals/golden_dev/manifest.json')
        missing = 'missing-dev-file.csv'
        with patch.object(gate.j, 'read',return_value={'cases':{'case':{'files':[missing]}}}):
            check = gate.validate_stage(stage)
            self.assertEqual(check['status'],'BLOCKED')
            self.assertIn(missing,str(check['errors']))
        self.assertTrue(manifest['cases'])
        original = (ws/'BUILD').read_bytes()
        changes = {'BUILD':'next','tools/new_file.py':'value=1'}
        key = gate.apply_with_rollback(ws,changes,run_tests=False)['release_id']
        gate.rollback(ws,key)
        self.assertEqual((ws/'BUILD').read_bytes(),original)
        self.assertFalse((ws/'tools/new_file.py').exists())
        def crash(root):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            gate.apply_with_rollback(ws,changes,run_tests=False,post_swap_hook=crash)
        self.assertTrue(gate.recover(ws)[0]['rolled_back'])
        self.assertEqual((ws/'BUILD').read_bytes(),original)
        self.assertEqual(gate.recover(ws),[])

    def test_default_validation(self):
        if os.environ.get('OPS_STAGE_ROOT') == str(ROOT):
            # Already running inside validate_stage's full discovery.
            self.assertEqual([p.name for p in (ROOT/j.EVENTS).iterdir()],[j.SEED])
        else:
            result = self.call('validate')
            self.assertEqual(result['status'],'BLOCKED')
            validated = gate.validate(ROOT)
            self.assertTrue(validated['ok'],validated)
            self.assertEqual(validated['unittest_rc'],0)

    def test_skills(self):
        retired = 'context_pack restock_calc memory_store auth_ledger excel_guard html_validator weekly_labeler sp_term_planner render_approval artifact_guard'
        folder = ROOT/'evolution/skills_sync'
        paths = list((folder if folder.exists() else ROOT/'.agents/skills').glob('*/SKILL.md'))
        self.assertEqual(len(paths),10)
        for path in paths:
            body = path.read_text(encoding='utf8')
            self.assertIn('python ops.py',body)
            self.assertFalse(any(name+'.py' in body for name in retired.split()))

    def test_excel_and_sheets(self):
        from openpyxl import Workbook, load_workbook
        path = self.root/'multi.xlsx'
        book = Workbook()
        ws = book.create_sheet('Week')
        ws['A1'] = '标题'
        ws.append([])
        ws.append([])
        ws.append(['ASIN','原标签','周销','毛利率'])
        ws.append(['A','B1',5,-.1])
        month = book.create_sheet('Month')
        month.append(['ASIN','30天毛利率'])
        month.append(['A',.1])
        book.save(path)
        out = self.call('weekly_label',path,'--month',path,'--month-sheet','Month','--site','UK')
        self.assertEqual(out['items'][0]['new_label'],'铺货-B2')
        with self.assertRaises(ValueError):
            excel.patch(path,{'Week!F8':'bad'},[])
        draft = load_workbook(BytesIO(excel.report([{'=1+1':'=2+2'}],[dict(name='=1')])))
        self.assertTrue(draft.worksheets[1].protection.sheet)
        self.assertTrue(all(c.data_type != 'f' for s in draft for row in s for c in row))
