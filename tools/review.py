"""Offline review of the last 14 days. No causal claims."""
import os
from collections import Counter
from datetime import timedelta
from pathlib import Path
from kernel import journal as j
from tools import capture, evidence


def outcome(action):
    if not action.get('receipt'):
        return '未核验执行'
    if action.get('confounders'):
        return '有混杂因素'
    return '已附回执和报告，待核对变化' if action.get('report') else '缺结果报告'


def decision(root, key, receipt=None, confounders=(), report=None):
    j.check(j.identifier(key), '动作编号错误')
    file = root/j.LOCAL/'actions'/(key+'.json')
    record = j.read(file)
    if receipt:
        j.check(Path(receipt).is_file() and Path(receipt).stat().st_size, '缺回执')
        record['receipt'] = j.digest(Path(receipt).read_bytes())
    if report:
        j.check(record.get('receipt') and Path(report).is_file() and Path(report).stat().st_size, '先核对执行回执')
        record['report'] = j.digest(Path(report).read_bytes())
    record['confounders'] = sorted(set(record.get('confounders', [])) | set(confounders))
    j.save(file, record, replace=True)
    evidence.record(root, 'sp_ads', evidence.from_outcome(record), key, record.get('site'))
    return outcome(record)


def review(root, days=14):
    j.check(type(days) is int and 1 <= days <= 3650, '复盘天数超出范围')
    start = j.cutoff(None) - timedelta(days=days)
    local = root/j.LOCAL
    turns = capture.sessions(root)
    files = capture.edits(root)
    entries = j.replay(j.records(root))
    end = j.cutoff(None)
    recent = [e for e in entries if start <= j.cutoff(e['at']) <= end]
    signals = Counter(e['value'] for e in recent if e['kind'] == 'signal')
    runs = [j.read(p) for p in (local/'runs').glob('*.json')]
    runs = [r for r in runs if start <= j.cutoff(r['at']) <= end]
    actions = [j.read(p) for p in (local/'actions').glob('*.json')]
    outcomes = Counter(outcome(a) for a in actions if start <= j.cutoff(a['at']) <= end)
    lines = [f'# 近{days}天复盘', '', '## 采集覆盖',
             f"本机 {len(runs)} 次，共 {len({r['task'] for r in runs})} 个任务，未完成 {sum(r['state']=='started' for r in runs)} 次。",
             f"会话{'已接入' if turns['enabled'] else '未接入'}，格式异常 {turns['drift']}，半行待续 {turns['partial']}。",
             f"手改 {files.get('edited',0)}，未改 {files.get('unchanged',0)}，未匹配 {files['unmatched']}，歧义 {files.get('ambiguous',0)}。",
             '跨机观察次数 ' + j.dump(signals), '', '## 优先待核（按独立任务计数）']
    issues = {}
    for r in sorted(runs, key=lambda x: x['at']):
        if r['state'] in ('error', 'review'):
            issues.setdefault((r['flow'], r['reason']), {})[r['task']] = r.get('sample') or r['id']
    for (flow, reason), tasks in sorted(issues.items(), key=lambda i: -len(i[1]))[:5]:
        lines.append(f'- {flow} · {reason} · {len(tasks)} 个任务 · {list(tasks.values())[-1]}')
    lines.append('## 手改与口头反馈（仅观察，未确认）')
    for folder in ('edits', 'turns'):
        for p in sorted((local/folder).glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            e = j.read(p)
            if start <= j.cutoff(e['at']) <= end and e.get('changes', True):
                lines.append(f"- {e.get('tag', '手改')} · {p.relative_to(root)}")
    lines += ['## 已确认规则与样例'] + [
        f"- {e['site']} / {e['flow']} / {e['kind']} · {e['id']}" for e in recent if e['kind'] not in ('signal','evidence')]
    ids = [e['id'] for e in recent if e['kind'] == 'evidence']
    large = sum(e['kind'] == 'evidence' and e['value'] == {'type':'edit','state':'many'} for e in recent)
    lines += ['## 跨机结构证据（仅观察）'] + [f'- python ops.py reproduce {key}' for key in ids]
    lines += ['## 广告草案跟踪（不作因果推断）', j.dump(outcomes)]
    path = root/'memory/views/REVIEW_INBOX.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.'+j.uuid.uuid4().hex+'.tmp')
    tmp.write_text('\n'.join(lines)+'\n', encoding='utf8')
    os.replace(tmp, path)
    return dict(report=str(path), days=days, evidence=ids, large_edits=large, sessions=turns, files=files, signals=dict(signals))
