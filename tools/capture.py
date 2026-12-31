"""Offline observations. Original text, workbook values and filenames stay local."""
import os
import re
from collections import defaultdict
from pathlib import Path, PureWindowsPath
from openpyxl import load_workbook
from kernel import journal as j


def inside(path, root):
    if not path:
        return False
    if PureWindowsPath(root).drive:
        import ntpath
        return PureWindowsPath(ntpath.normpath(path)).is_relative_to(PureWindowsPath(ntpath.normpath(root)))
    return Path(path).resolve().is_relative_to(Path(root).resolve())


def classify(text):
    if not text or re.search(r'# AGENTS.md|# Amazon Ops Harness|<environment_context>|<CONTEXT_SUMMARY>', text):
        return None
    for pattern, tag in [('先按推荐|今天急', 'deferred'), ('拒绝|否决|不要|别再', 'veto'),
                         ('新流程|对账|第一次', 'request'), ('很好|标杆|做得好', 'praise'),
                         ('不对|错|改|太长|啰嗦', 'correction')]:
        if re.search(pattern, text):
            return tag
    return 'turn'


def sessions(root):
    local = root/j.LOCAL
    folder = Path(os.environ.get('OPS_SESSIONS') or local/'sessions')
    counts = dict(saved=0, partial=0, drift=0, enabled=folder.is_dir())
    if not folder.is_dir():
        j.check(not os.environ.get('OPS_SESSIONS'), '授权会话目录不存在')
        return counts
    for file in folder.rglob('*.jsonl'):
        if not inside(file, folder):
            continue
        key = j.digest(str(file.resolve()).encode())
        cursor = local/'offsets'/(key+'.json')
        state = j.read(cursor) if cursor.exists() else {}
        with file.open('rb') as f:
            start = state.get('pos', 0)
            f.seek(max(0, start-128))
            if j.digest(f.read(min(start, 128))) != state.get('tail'):
                state, start = {}, 0
            f.seek(start)
            cwd = state.get('cwd')
            while True:
                pos = f.tell()
                raw = f.readline()
                if not raw:
                    break
                if not raw.endswith(b'\n'):
                    counts['partial'] += 1
                    break
                try:
                    obj = j.loads(raw)
                    kind, data = obj['type'], obj.get('payload', {})
                    if kind in ('session_meta', 'turn_context'):
                        cwd = data.get('cwd') if kind == 'session_meta' else data.get('cwd', cwd)
                    elif kind == 'response_item' and data.get('role') == 'user' and inside(data.get('cwd', cwd), root):
                        text = data['content']
                        if isinstance(text, list):
                            text = '\n'.join(c['text'] for c in text if c.get('type') in ('input_text', 'text'))
                        tag = classify(text)
                        if tag:
                            tid = j.digest(key.encode()+str(pos).encode()+raw)
                            target = local/'turns'/(tid+'.json')
                            if not target.exists():
                                j.save(target, dict(text=text, tag=tag, at=j.now()))
                                counts['saved'] += 1
                            j.signal(root, 'dialogue', tag, key=tid)
                    elif kind not in ('response_item', 'event_msg', 'compacted'):
                        counts['drift'] += 1
                except (KeyError, TypeError, AttributeError, ValueError) as exc:
                    if isinstance(exc, ValueError) and not isinstance(exc, (UnicodeError, j.json.JSONDecodeError)):
                        raise
                    counts['drift'] += 1
            f.seek(max(0, pos-128))
            tail = j.digest(f.read(min(pos, 128)))
            j.save(cursor, dict(cwd=cwd, pos=pos, tail=tail), replace=True)
    return counts


def cells(path):
    w = load_workbook(path, read_only=True)
    result, keys = {}, set()
    try:
        for sheet in w:
            rows = iter(sheet.values)
            names = [str(x or '').strip().casefold() for x in next(rows, [])]
            head = [h for h in names if h]
            j.check(len(set(head)) == len(head), '重名字段不能比较')
            key = next((h for h in ('asin', 'sku', 'product_id', '客户搜索词', '单号', 'term', 'ref') if h in names), None)
            group = [names.index(x) for x in ('店铺','store','站点','site',key) if x in names]
            for i, row in enumerate(rows, 2):
                if not any(v is not None for v in row):
                    continue
                pk = tuple(str(row[k]).strip() for k in group if names[k] == key or row[k] is not None) if key else (f'row{i}',)
                idx = sheet.title, pk
                j.check(idx not in keys and all(x and x != 'None' for x in pk), '缺失或重复主键')
                keys.add(idx)
                for k, v in enumerate(row):
                    if v is not None:
                        result[sheet.title, pk if names[k] else (f'row{i}',), names[k] or f'#{k}'] = str(v) if not isinstance(v, (float,int)) else v
    finally:
        w.close()
    return keys, result


def edits(root):
    local = root/j.LOCAL
    outputs = root/'outputs'
    drafts = {p.stem: j.read(p) for p in (local/'deliveries').glob('*.json')}
    owners = defaultdict(list)
    for key, d in drafts.items():
        owners[d['path']].append(key)
    unmatched = set(drafts)
    counts = defaultdict(int)
    signatures = defaultdict(list)
    cache = {}
    for key in drafts:
        try:
            keys, cache[key] = cells(local/'snapshots'/(key+'.xlsx'))
            if keys and all(not pk[0].startswith('row') for _, pk in keys):
                signatures[frozenset(keys)].append(key)
        except ValueError:
            counts['ambiguous'] += 1
    for path in sorted(outputs.rglob('*.xlsx')):
        if path.name.startswith('~$') or not inside(path, outputs):
            continue
        name = path.relative_to(root).as_posix()
        try:
            keys, current = cells(path)
        except ValueError:
            counts['ambiguous'] += 1
            continue
        matches = owners.get(name) or signatures.get(frozenset(keys), [])
        if len(matches) != 1 or matches[0] not in cache:
            counts['ambiguous'] += 1
            continue
        key = matches[0]
        unmatched.discard(key)
        old = cache[key]
        changes = [dict(cell=k, before=old.get(k), after=current.get(k)) for k in sorted(old.keys() | current.keys())
                   if old.get(k) != current.get(k)]
        tag = 'edited' if changes else 'unchanged'
        counts[tag] += 1
        token = j.digest(j.dump([name, key, changes]).encode())
        record = local/'edits'/(token+'.json')
        if not record.exists():
            j.save(record, dict(at=j.now(), path=name, draft=key, changes=changes))
        j.signal(root, drafts[key]['flow'], tag, key=token)
    for key in unmatched:
        j.signal(root, drafts[key]['flow'], 'unmatched', key=key)
    return dict(counts, unmatched=len(unmatched))


def hook(root, payload):
    """Optional stdin adapter for project-scoped user-prompt events."""
    j.check(inside(payload.get('cwd'), root), '非本项目对话')
    text = payload.get('prompt')
    tag = classify(text)
    if tag:
        key = j.digest(j.dump(payload).encode())
        path = root/j.LOCAL/'turns'/(key+'.json')
        if not path.exists():
            j.save(path, dict(text=text, tag=tag, at=j.now()))
        j.signal(root, 'dialogue', tag, key=key)
    return dict(saved=bool(tag))
