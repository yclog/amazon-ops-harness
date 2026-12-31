"""Offline observations. Original text, workbook values and filenames stay local."""
import os
import re
from collections import defaultdict
from pathlib import Path, PureWindowsPath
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


def _norm_header(v):
    return re.sub(r'\s+', ' ', str(v or '').strip()).casefold()


def _norm_key_val(v):
    if v is None:
        return ''
    s = str(v).strip()
    return '' if s == 'None' else s


def cells(path):
    from openpyxl import load_workbook
    w = load_workbook(path, data_only=False, read_only=False)
    result, keys = {}, set()
    try:
        for sheet in w:
            max_row, max_col = sheet.max_row, sheet.max_column
            if not max_row or not max_col:
                continue
            merged = {}
            for rng in sheet.merged_cells.ranges:
                val = sheet.cell(rng.min_row, rng.min_col).value
                for r in range(rng.min_row, rng.max_row + 1):
                    for c in range(rng.min_col, rng.max_col + 1):
                        merged[r, c] = (rng.min_row, rng.min_col, val)
            v_merges = [rng.max_row for rng in sheet.merged_cells.ranges if rng.min_row == 1 and 2 <= rng.max_row <= 4]
            h_merge_r1 = max_row >= 2 and any(
                rng.min_row == 1 and rng.max_row == 1 and rng.max_col > rng.min_col
                for rng in sheet.merged_cells.ranges
            )
            header_rows = max(v_merges) if v_merges else (2 if h_merge_r1 else 1)
            start_row = header_rows + 1
            raw_h = []
            for c in range(1, max_col + 1):
                parts = []
                for r in range(1, min(header_rows, max_row) + 1):
                    if (r, c) in merged:
                        v = merged[r, c][2] if merged[r, c][0] == r else None
                    else:
                        v = sheet.cell(r, c).value
                    h = _norm_header(v)
                    if h:
                        parts.append(h)
                base = parts[-1] if parts else ''
                parent = '/'.join(parts[:-1]) if len(parts) > 1 else ''
                raw_h.append((parent, base))
            counts = defaultdict(int)
            for _, base in raw_h:
                if base:
                    counts[base] += 1
            names = []
            seen = defaultdict(int)
            for parent, base in raw_h:
                if not base:
                    names.append('')
                    continue
                cand = f'{parent}/{base}' if counts[base] > 1 and parent and parent != base else base
                seen[cand] += 1
                names.append(cand if seen[cand] == 1 else f'{cand}#{seen[cand]}')
            id_cols = [names.index(h) for h in ('action_id', 'asin', 'sku', 'msku', 'product_id', '客户搜索词', '单号', 'term', 'ref') if h in names]
            scope_cols = [names.index(h) for h in ('店铺', 'store', '站点', 'site', '国家', 'marketplace', 'country') if h in names]
            anchor_cols = [names.index(h) for h in (
                '品名', '产品名称', '商品名称', '产品信息', '中文品名', '英文品名',
                '型号', '规格', '款式', 'product_name', 'item_name', 'model',
            ) if h in names]
            for idx_c, h in enumerate(names):
                if '品名' in h and idx_c not in anchor_cols:
                    anchor_cols.append(idx_c)
            carry_anchors, carry_ids = {}, {}
            dup_counts = defaultdict(int)
            for i in range(start_row, max_row + 1):
                raw_row = [sheet.cell(i, c).value for c in range(1, max_col + 1)]
                if not any(v is not None and str(v).strip() != '' for v in raw_row):
                    carry_anchors, carry_ids = {}, {}
                    continue
                eff_row = [
                    merged[i, c][2] if (i, c) in merged and merged[i, c][0] >= start_row else raw_row[c - 1]
                    for c in range(1, max_col + 1)
                ]
                has_id = any(_norm_key_val(eff_row[k]) for k in id_cols)
                has_anchor = any(_norm_key_val(eff_row[k]) for k in anchor_cols)
                if has_id or has_anchor:
                    carry_anchors = {k: _norm_key_val(eff_row[k]) for k in anchor_cols if _norm_key_val(eff_row[k])}
                    carry_ids = {k: _norm_key_val(eff_row[k]) for k in id_cols if _norm_key_val(eff_row[k])}
                elif any(_norm_key_val(eff_row[k]) for k in scope_cols) and (carry_anchors or carry_ids):
                    for k, val in carry_anchors.items():
                        eff_row[k] = val
                    for k, val in carry_ids.items():
                        eff_row[k] = val
                scopes = tuple(_norm_key_val(eff_row[k]) for k in scope_cols if _norm_key_val(eff_row[k]))
                chosen_id = next((_norm_key_val(eff_row[k]) for k in id_cols if _norm_key_val(eff_row[k])), None)
                anchors = tuple(_norm_key_val(eff_row[k]) for k in anchor_cols if _norm_key_val(eff_row[k]))
                explicit_id = chosen_id is not None
                if explicit_id:
                    pk = (*scopes, chosen_id)
                    if 'bucket' in names and 'term' in names:
                        pk = (*pk, _norm_key_val(eff_row[names.index('term')]))
                elif anchors:
                    pk = (*scopes, *anchors)
                else:
                    pk = (f'row{i}', *scopes)
                idx = sheet.title, pk
                if idx in keys:
                    if header_rows == 1 and explicit_id:
                        j.check(False, '缺失或重复主键')
                    dup_counts[idx] += 1
                    pk = (*pk, f'#{dup_counts[idx]}')
                    idx = sheet.title, pk
                j.check(all(x and x != 'None' for x in pk), '缺失或重复主键')
                keys.add(idx)
                for k, v in enumerate(raw_row):
                    if v is not None:
                        col = names[k] if k < len(names) and names[k] else f'#{k}'
                        row_pk = pk if (k < len(names) and names[k]) else (f'row{i}',)
                        result[sheet.title, row_pk, col] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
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
        if changes:
            from tools import evidence
            evidence.record(root, drafts[key]['flow'], evidence.from_edit(dict(changes=changes)), token)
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
