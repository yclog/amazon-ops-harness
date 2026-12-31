"""Two work weeks, two independent local working trees. No external accounts."""
import json
import os
from datetime import datetime
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from kernel import journal as j
from tools import sync

ROOT = Path(__file__).resolve().parents[1]


def book(path, *rows):
    w = Workbook()
    for row in rows:
        w.active.append(row)
    w.save(path)


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, text=True).strip()


CLOCK = '''
import runpy, sys
from kernel import journal as j
class Clock(j.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2027, 1, day, 12, tzinfo=tz)
day = int(sys.argv.pop(1))
j.datetime = Clock
runpy.run_path('ops.py', run_name='__main__')
'''


@patch.dict(os.environ, OPS_SESSIONS='')
class Fortnight(unittest.TestCase):
    def test_two_machines(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp)/'A', Path(tmp)/'B'
            a.mkdir()
            for name in ['ops.py', 'kernel', 'tools', 'sync.sh', 'sync.cmd', '.gitignore']:
                p = ROOT/name
                if p.is_dir():
                    shutil.copytree(p, a/name, ignore=shutil.ignore_patterns('__pycache__'))
                else:
                    shutil.copy(p, a/name)
            (a/'memory/events').mkdir(parents=True)
            shutil.copy(ROOT/'memory/events'/j.SEED, a/'memory/events')
            git(a, 'init', '-q', '-b', 'practice')
            git(a, 'config', 'user.email', 'local@example.invalid')
            git(a, 'config', 'user.name', 'Practice')
            git(a, 'add', '.')
            git(a, 'commit', '-qm', 'start')
            git(a, 'clone', '-q', '--no-local', str(a), str(b))

            day = 1
            def run(root, *args, rc=0):
                p = subprocess.run([sys.executable, '-c', CLOCK, str(day), *map(str, args)], cwd=root,
                                   capture_output=True, text=True, encoding='utf8')
                self.assertEqual(p.returncode, rc, (args, p.stdout, p.stderr))
                return json.loads(p.stdout)

            def csv(name, content):
                (a/name).write_text(content, encoding='utf8')
                return a/name

            # Day 1. Sourcing, copy locks and a delivered sheet.
            price = csv('price.csv', 'ASIN,报价\nA,59.99\nB,60\nC,\n')
            self.assertEqual([r['eligible'] for r in run(a, 'selection', price, '--site', 'UK')['items']], [True, False, None])
            source = a/'source.xlsx'
            book(source, ['ASIN', '标题', '建议采购量'], ['A', '保留', 20], ['B', '原文', 40])
            w = load_workbook(source)
            w.active['U3'], w.active['V3'] = '锁格', '=1+1'
            w.save(source)
            original = source.read_bytes()
            args = ('listing', source, '--output', 'outputs/draft.xlsx', '--product-id', 'uk_px7909_cable',
                    '--site', 'UK', '--updates')
            for key in ('$U$3', 'U03', 'Sheet!V3'):
                run(a, *args, json.dumps({key: 'oops'}), rc=2)
            run(a, *args, '{"C2":80}')
            self.assertEqual(source.read_bytes(), original)

            # Days 2–3. Attribution and German percentages.
            day = 2
            weekly = csv('week.csv', '站点,ASIN,原标签,周销,毛利率\nDE,A,B1,21,"10,0%"\nDE,B,,21,20%\nDE,C,B1,25,15%\n')
            labels = run(a, 'weekly_label', weekly, '--site', 'DE')['items']
            self.assertEqual(labels[0]['new_label'], '铺货-B2')
            self.assertIsNone(labels[1]['new_label'])
            self.assertEqual(labels[2]['new_label'], '铺货-B1')
            day = 3
            ads = csv('ads.csv', '客户搜索词,点击,订单,广告订单,销售额,广告销售额,花费\n'
                      'kabel,10,9,2,€90,€20,"€1,23"\n')
            draft = run(a, 'sp_ads', ads, '--site', 'DE')
            line = draft['eligible_terms'][0]
            self.assertEqual((line['orders'], line['sales'], line['spend']), (2, 20, 1.23))
            self.assertEqual(draft['currency'], 'EUR')
            self.assertEqual(draft['status'], 'draft_pending_human_approval')

            # Day 4. Actual exit-0 anomalies and a nonzero parsing failure.
            day = 4
            stock = csv('stock.csv', 'ASIN,周销,可用库存,FBA可售,电话\nA,10,5,5,13800138000\n'
                        'A,10,5,3,\nB,8,1,1,\nB,,1,1,\nC,10,0,0,\n')
            result = run(a, 'restock', stock, '--site', 'DE')
            self.assertEqual(result['total_eligible_qty'], 80)
            self.assertEqual([r['raw_gap'] for r in result['items']], [None, None, 80])
            dirty = csv('dirty.csv', 'ASIN,周销,可用库存,姓名\n' +
                        ''.join(f'A{i},1,1,SECRET\n' for i in range(20)) + 'BAD,1,错值,SECRET\n')
            isolated = run(a, 'restock', dirty, '--site', 'DE', rc=0)
            self.assertEqual(isolated['total_eligible_qty'], 20 * 7)
            self.assertEqual(isolated['unknown_count'], 1)
            broken = csv('broken.csv', 'ASIN,周销,可用库存,可用\nA,1,1,1\n')
            failure = run(a, 'restock', broken, '--site', 'DE', rc=2)
            for event in (isolated, result):
                sample = (a/event['sample']).read_text(encoding='utf8')
                self.assertNotRegex(sample, 'SECRET|13800138000|错值')
                self.assertLessEqual(len(json.loads(sample)['rows']), 6)
            self.assertIn('INVALID', (a/isolated['sample']).read_text())
            self.assertIn('error', failure)

            # Day 5. Draft survives Save As, reordered WPS rows and columns.
            day = 5
            w = load_workbook(a/'outputs/draft.xlsx')
            s = w.active
            s['B1'], s['C1'] = '建议采购量', '标题'
            s['A2'], s['B2'], s['C2'] = 'B', 40, '原文'
            s['A3'], s['B3'], s['C3'] = 'A', 48, '保留'
            w.save(a/'outputs/最终.xlsx')
            sessions = a/'memory/runtime/sessions'
            sessions.mkdir(parents=True)
            lines = [{'type': 'session_meta', 'payload': {'cwd': str(a)}}]
            for t in ('太长了，改短点 SECRET', '这个例子很好', '不要这个词', '新流程，货代账单对账', '今天急，先按推荐出表'):
                lines.append({'type': 'response_item', 'payload': {'role': 'user', 'content': t}})
            (sessions/'demo.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in lines))
            run(a, 'review')
            reviews = list((a/'memory/runtime/edits').glob('*.json'))
            changes = [d for path in reviews for d in j.read(path)['changes']]
            self.assertEqual([(d['before'], d['after']) for d in changes], [(80, 48)])
            self.assertEqual(len(list((a/'memory/runtime/turns').glob('*.json'))), 5)

            # Days 6–7. Candidate data only. Human confirmation is an independent step.
            day = 6
            def confirm(kind, flow, value, answer='确认共享', **kw):
                with patch.object(j, 'now', return_value=datetime(2027, 1, day, 12, tzinfo=j.TZ).isoformat()):
                    return confirm_card(kind, flow, value, answer, kw)

            def confirm_card(kind, flow, value, answer, kw):
                card = j.propose(a, kind, flow, 'DE', value, **kw)
                meta = j.approval_card(a, card)
                reply = f"{answer} #{meta['code']} [{meta['scope']}]"
                return j.promote(a, card, reply)

            for answer in ('行', '不要以后都这样', '只是引用‘以后长期替换’，我没同意', '仅本次 以后长期替换'):
                with self.assertRaises(PermissionError):
                    confirm('policy', 'weekly_label', 'traffic', answer)
            confirm('policy', 'weekly_label', 'traffic', '以后长期替换')
            confirm('policy', 'restock', 6, '以后长期替换')
            confirm('positive', 'listing', '先写适配范围', product='item')
            confirm('negative', 'listing', '避免重复描述零件', product='item')
            confirm('reject', 'sp_ads', 'kabel', product='item')
            day = 7
            bill = csv('bill.csv', '单号,应付,实收\nA,€10,€12\n')
            recipe = ['单号', '应付', '实收']
            trial = run(a, 'freight', bill, '--site', 'DE', '--compare', *recipe)
            self.assertEqual(trial['items'][0]['delta'], 2)
            confirm('recipe', 'freight', recipe)
            run(a, 'review')
            report = (a/'memory/views/REVIEW_INBOX.md').read_text(encoding='utf8')
            self.assertIn('手改', report)
            self.assertIn('待核', report)
            sync.commit_events(a)
            self.assertEqual(git(a, 'status', '--porcelain'), '')
            self.assertNotIn('SECRET', git(a, 'grep', '-h', '.', '--', 'memory/events'))
            git(b, 'pull', '--ff-only')
            run(b, 'review')
            self.assertEqual(git(b, 'status', '--porcelain'), '')

            # Days 8–14. No repeated flags for learned rules, no drafts copied.
            day = 8
            self.assertFalse((b/'outputs/draft.xlsx').exists())
            earlier = run(b, 'context', 'weekly_label', '--site', 'DE', '--as-of', '2027-01-05')
            self.assertFalse(any(e['kind'] == 'policy' for e in earlier))
            for file in (weekly, stock, ads, bill):
                shutil.copy(file, b/file.name)
            labels = run(b, 'weekly_label', weekly.name, '--site', 'DE')['items']
            self.assertEqual([r['new_label'] for r in labels], ['黄', None, '黄'])
            day = 9
            self.assertEqual(run(b, 'restock', stock.name, '--site', 'DE')['total_eligible_qty'], 60)
            self.assertEqual(run(b, 'restock', stock.name, '--site', 'UK')['total_eligible_qty'], 80)
            day = 10
            self.assertEqual(run(b, 'freight', bill.name, '--site', 'DE')['items'][0]['delta'], 2)
            day = 11
            self.assertEqual(run(b, 'sp_ads', ads.name, '--site', 'DE', '--product-id', 'item')['eligible_terms'], [])
            day = 12
            context = run(b, 'context', 'listing', '--site', 'DE', '--product-id', 'item')
            self.assertEqual({e['kind'] for e in context if e['product']}, {'positive', 'negative'})
            day = 13
            self.assertEqual(run(b, 'sp_ads', ads.name, '--site', 'DE', '--product-id', 'other')
                             ['eligible_terms'][0]['term'], 'kabel')
            day = 14
            summary = run(b, 'review')['signals']
            for tag in ('edited', 'unchanged', 'correction', 'praise', 'request', 'deferred', 'veto', 'explore', 'error', 'review'):
                self.assertGreater(summary[tag], 0)
            self.assertEqual(summary['edited'], 1)
            self.assertEqual(len(list((a/'memory/runtime/turns').glob('*.json'))), 5)
