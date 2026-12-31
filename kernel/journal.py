"""Small append-only journal. Shared entries are closed records, never tool payloads."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

SEED = 'seed_0001_baseline.json'
SEED_HASH = 'c0ccfe0f0b9ab9da7636351bca69aba7c06a175e42ff4a67ee30a9ae2d4e55ca'
SITES = ('UK', 'DE', 'FR', 'ES', 'IT')
FLOWS = ('listing', 'weekly_label', 'restock', 'selection', 'sp_ads')
SIGNALS = ('ok', 'error', 'review', 'edited', 'unchanged', 'unmatched', 'correction',
           'praise', 'veto', 'request', 'deferred', 'turn', 'explore', 'ambiguous')
TZ = timezone(timedelta(hours=8))
LOCAL = Path('memory/runtime')
EVENTS = Path('memory/events')


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), '重复字段')
    return result


def loads(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda x: check(False, x))


def read(path):
    return loads(path.read_text(encoding='utf8'))


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def save(path, data, *, replace=False):
    """Publish complete bytes only. A concurrent different writer never wins silently."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write((dump(data)+'\n').encode())
        f.flush()
        os.fsync(f.fileno())
    try:
        if replace:
            os.replace(tmp, path)
        else:
            try:
                os.link(tmp, path)
            except FileExistsError:
                check(path.read_bytes() == tmp.read_bytes(), '记录编号冲突')
    finally:
        tmp.unlink(missing_ok=True)


def now():
    return datetime.now(TZ).isoformat(timespec='microseconds')


def cutoff(value):
    if not value:
        return datetime.now(TZ)
    if len(value) == 10:
        return datetime.combine(date.fromisoformat(value), time.max, TZ)
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    check(stamp.tzinfo, '时间需带时区')
    return stamp.astimezone(TZ)


def short(s):
    return (isinstance(s, str) and 0 < len(s.strip()) <= 120 and s.isprintable()
            and not re.search(r'@|\d{9}|\d{3}-\d{7}-\d{7}|https?://|[\\/]', s))


def identifier(s):
    return isinstance(s, str) and re.fullmatch('[a-z0-9]{32}', s)


def validate(e):
    check(set(e) == {'id', 'at', 'kind', 'flow', 'product', 'site', 'stage', 'value', 'until', 'replaces'},
          '记录字段不合规')
    check(identifier(e['id']) and e['at'] and len(e['at']) > 10, '编号或日期错误')
    at = cutoff(e['at'])
    k, f, p, v = (e[x] for x in ('kind', 'flow', 'product', 'value'))
    check(re.fullmatch('[a-z][a-z_]{1,31}', f), '业务名无效')
    check(e['site'] in (*SITES, 'EU', 'ALL'), '站点无效')
    check(k == 'signal' or p is None or e['site'] != 'ALL', '单品不能跨所有站点')
    check(p is None or (short(p) and re.fullmatch(r'[\w.-]+', p)), '单品编号错误')
    check(e['stage'] in (None, 'sourcing', 'pre_launch', 'launch', 'mature', 'clearance', 'retired'), '阶段错误')
    check(e['replaces'] is None or identifier(e['replaces']), '替代编号错误')
    check(e['until'] is None or (k == 'temporary' and date.fromisoformat(e['until']) >= at.date()), '期限错误')
    if k == 'signal':
        check(v in SIGNALS and not any((p, e['replaces'], e['stage'])), '非法采集记录')
    elif k == 'policy':
        check((f == 'weekly_label' and v in ('traffic', 'classic')) or
              (f == 'restock' and type(v) is int and 1 <= v <= 52), '未知计算规则')
        check(not p and not e['stage'] and e['site'] in SITES, '计算规则必须限定站点')
    elif k == 'recipe':
        check(f not in (*FLOWS, 'context', 'review', 'sync', 'promote', 'init', 'capture', 'decision'),
              '不能覆盖现有入口')
        check(type(v) is list and len(v) == 3 and all(short(x) and re.fullmatch(r'[\w -]+', x) for x in v)
              and len({x.strip().casefold() for x in v}) == 3, '对账需提供三个不同列名')
        check(not p and not e['stage'] and e['site'] in SITES, '对账须指定站点')
    elif k == 'guide':
        check(short(v) and e['site'] in SITES and not p, '操作说明须简短且限站点')
    elif k in ('fact', 'positive', 'negative', 'reject', 'lesson', 'temporary', 'lock'):
        check(short(v) and (k == 'lesson' or p), '单品经验需指定商品且仅限脱敏摘要')
        check(k != 'temporary' or e['until'], '临时例外必须有期限')
        check(k != 'lock' or re.fullmatch(r'(?:[^!]+!)?\$?[a-zA-Z]+\$?\d+', v), '锁格坐标错误')
    else:
        raise ValueError('未知记录类型')
    return e


def replay(entries):
    by_id = {}
    for e in entries:
        validate(e)
        check(dump(by_id.setdefault(e['id'], e)) == dump(e), '同编号不同内容，停止重建')
    active = {}
    slots = {}
    for e in sorted(by_id.values(), key=lambda x: (cutoff(x['at']), x['id'])):
        scope = tuple(e[x] for x in ('kind', 'flow', 'product', 'site', 'stage'))
        previous = e['replaces']
        if previous:
            old = active.pop(previous, None)
            check(old and all(old[x] == e[x] for x in ('kind', 'flow', 'product', 'site', 'stage'))
                  and cutoff(old['at']) < cutoff(e['at']), '跨范围、陈旧或并发替换')
        if e['kind'] in ('policy', 'recipe', 'guide'):
            check(slots.get(scope) == previous, '同一站点存在竞争版本')
            slots[scope] = e['id']
        active[e['id']] = e
    return list(active.values())


def records(root):
    # A proposed or hand-dropped card is not evidence. Trust this checkout's
    # reviewed history and receipts issued here, never a self-declared actor.
    tracked = {}
    if (root/'.git').exists():
        lines = subprocess.check_output(['git', 'ls-tree', '-r', 'HEAD', 'memory/events'], cwd=root, text=True)
        for line in lines.splitlines():
            attrs, name = line.split('\t')
            tracked[Path(name).name] = attrs.split()[-1]
    paths = sorted((root/EVENTS).iterdir())
    check(set(tracked) <= {p.name for p in paths}, '已有记录被删除')
    check((root/EVENTS/SEED) in paths, '缺初始档案')
    for path in paths:
        check(path.is_file() and not path.is_symlink(), '事件目录有异常文件')
        if path.name == SEED:
            check(digest(path.read_bytes().replace(b'\r\n', b'\n')) == SEED_HASH, '初始档案被修改')
            continue
        check(path.stat().st_size < 4096, '记录过大')
        e = validate(read(path))
        check(path.name == e['id']+'.json' and path.read_text(encoding='utf8') == dump(e)+'\n', '事件文件不规范')
        if path.name in tracked:
            raw = (dump(e)+'\n').encode()
            oid = tracked[path.name]
            actual = hashlib.new('sha1' if len(oid) == 40 else 'sha256', f'blob {len(raw)}\0'.encode()+raw)
            check(actual.hexdigest() == oid, '已有记录被更改')
        else:
            receipt = root/LOCAL/'receipts'/path.name
            check(receipt.is_file() and read(receipt) == digest(dump(e).encode()), '未知来源，拒绝采纳')
        yield e


def context(root, flow, site=None, product=None, stage=None, as_of=None):
    end = cutoff(as_of)
    events = replay(e for e in records(root) if cutoff(e['at']) <= end and e['kind'] != 'signal')
    for item in read(root/EVENTS/SEED):
        p = item['payload']
        if cutoff(item['timestamp']) > end:
            continue
        scope = p.get('scope', p)
        events.append(dict(kind=p.get('tier', 'snapshot'), value=p['payload'], flow=p['namespace'],
                           product=p.get('entity_id', p.get('product_id')), site=scope['site'],
                           stage=scope.get('stage'), until=None, id=item['event_id'], at=item['timestamp']))
    return [e for e in events if e['flow'] in (flow, 'product')
            and (e['site'] == 'ALL' or e['site'] == site or (e['site'] == 'EU' and site in SITES[1:]))
            and (not e['product'] or e['product'] == product)
            and (not e['stage'] or e['stage'] == stage)
            and (not e['until'] or date.fromisoformat(e['until']) >= end.date())
            and (e['kind'] != 'snapshot' or date.fromisoformat(e['value']['observed_date']) <= end.date())]


def entry(kind, flow, site, value, product=None, stage=None, until=None, replaces=None):
    return validate(dict(id=uuid.uuid4().hex, at=now(), kind=kind, flow=flow, site=site, value=value,
                         product=product, stage=stage, until=until, replaces=replaces))


def publish(root, e):
    validate(e)
    save(root/LOCAL/'receipts'/(e['id']+'.json'), digest(dump(e).encode()))
    save(root/EVENTS/(e['id']+'.json'), e)


def signal(root, flow, tag, site=None, key=None):
    e = entry('signal', flow, site or 'ALL', tag)
    if key:
        e['id'] = digest(dump([flow, tag, key]).encode())[:32]
        if (root/EVENTS/(e['id']+'.json')).exists():
            return
    publish(root, e)


def candidate(root, key):
    check(identifier(key), '候选编号不合法')
    base = root/'evolution/candidates'
    path = base/key/'card.json'
    check(path.resolve() == root.resolve()/'evolution/candidates'/key/'card.json', '拒绝候选链接')
    return path


def propose(root, kind, flow, site, value, **kwargs):
    check(kind != 'signal', '观察不能直接生效')
    e = entry(kind, flow, site, value, **kwargs)
    replay([*records(root), e])
    save(candidate(root, e['id']), e)
    return e['id']


def promote(root, key):
    path = candidate(root, key)
    check(path.stat().st_nlink == 1 and path.stat().st_size < 4096, '候选必须是小型独立数据文件')
    check({p.name for p in path.parent.iterdir()} == {'card.json'}, '候选只允许一份数据，禁止脚本')
    e = validate(read(path))
    check(e['id'] == key and e['kind'] != 'signal', '候选内容错误')
    replay([*records(root), e])
    answer = '以后长期替换' if e['replaces'] or e['kind'] in ('policy','guide') else '确认共享'
    meaning = dict(guide='人工操作口径', positive='正例', negative='反例', reject='不再推荐', recipe='试用对账，实付减应付',
                   lock='锁格', lesson='经验', temporary='临时', fact='单品事实', policy='长期规则')
    scope = ' '.join(str(e[k]) for k in ('site', 'flow', 'product', 'stage', 'until') if e[k])
    old = next((r['value'] for r in records(root) if r['id'] == e['replaces']), '默认')
    value = e['value']
    if e['kind'] == 'policy':
        value = {'traffic':'三色灯，周毛利率≥20%绿、正数黄、负数红，零销或零毛利待核，保留特殊标签',
                 'classic':'原 B 档，恢复销量和月毛利复核'}.get(value, f'按 {value} 周备货')
    print(f"{scope} · {meaning[e['kind']]} · {old} → {value}。禁止共享原话、报表和个人信息。", file=sys.stderr)
    print(f'由本人输入「{answer}」生效，回车放弃', file=sys.stderr)
    if not sys.stdin.isatty() or input().strip() != answer:
        raise PermissionError('未明确同意，不变更')
    e['at'] = now()
    lock = root/LOCAL/'approval.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch(exist_ok=False)
    try:
        replay([*records(root), e])
        publish(root, e)
    finally:
        lock.unlink()
    return key
