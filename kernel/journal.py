"""Small append-only journal. Shared entries are closed records, never tool payloads."""
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

SEED = 'seed_0001_baseline.json'
SEED_HASH = '6b7f280b53d5e489d43685387fac5d739002ec33d56a7eb62851a1dedbfe53a9'
SITES = ('UK', 'DE', 'FR', 'ES', 'IT')
FLOWS = ('listing', 'weekly_label', 'restock', 'selection', 'sp_ads')
STAGES = (None, 'sourcing', 'pre_launch', 'launch', 'mature', 'clearance', 'retired')
SIGNALS = ('ok', 'error', 'review', 'edited', 'unchanged', 'unmatched', 'correction',
           'praise', 'veto', 'request', 'deferred', 'turn', 'explore', 'ambiguous')
PF_KEYS = {'title', 'confirmed_specs', 'locked_cells', 'incompatible_keywords', 'is_seasonal',
           'category', 'lifecycle_stage', 'msku', 'asin', 'product_id', 'primary_site', 'store'}
SNAP_KEYS = {'observed_date', 'days_of_cover', 'gross_margin_30d_ratio',
             'weekly_sales_units', 'available_stock_units', 'weekly_label'}
LOCK_RE = re.compile(r'(?:[^!]+!)?\$?[a-zA-Z]{1,3}\$?\d+')
NEG_APPROVAL_RE = re.compile(r'["\'“”‘’「」?？]|不要|不同意|没同意|并非|不是|只是|引用|别|勿|暂不|先不')
TEMP_APPROVAL_RE = re.compile(r'仅本次|只这?一次|临时|今天急|先试')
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
        return datetime.fromisoformat(now())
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


def _finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _validate_product_fact(v):
    if isinstance(v, str):
        check(short(v), '单品档案内容不合规')
        return
    check(type(v) is dict and bool(v) and set(v) <= PF_KEYS, '单品档案字段不合规')
    for fk, fv in v.items():
        if fk == 'locked_cells':
            check(type(fv) is list and len(fv) <= 50 and all(isinstance(x, str) and LOCK_RE.fullmatch(x) for x in fv),
                  '锁格列表不合规')
        elif fk == 'incompatible_keywords':
            check(type(fv) is list and len(fv) <= 30 and all(short(x) for x in fv), '不兼容词不合规')
        elif fk == 'is_seasonal':
            check(type(fv) is bool, '季节品标记须为布尔值')
        elif fk == 'confirmed_specs':
            check(type(fv) is dict and len(fv) <= 30
                  and all(short(sk) and (sv is None or type(sv) is bool or short(sv)) for sk, sv in fv.items()),
                  '规格字段不合规')
        elif fk == 'primary_site':
            check(fv is None or fv in (*SITES, 'EU'), '主站点不合规')
        elif fk == 'lifecycle_stage':
            check(fv is None or fv in STAGES, '生命周期阶段不合规')
        else:
            check(fv is None or short(fv), '单品档案文本不合规')


def _validate_snapshot(v):
    check(type(v) is dict and 'observed_date' in v and set(v) <= SNAP_KEYS, '快照字段不合规')
    obs = v['observed_date']
    check(isinstance(obs, str) and len(obs) == 10, '观测日期错误')
    date.fromisoformat(obs)
    for fk, fv in v.items():
        if fk == 'observed_date':
            continue
        if fk == 'weekly_label':
            check(fv is None or short(fv), '周标签快照不合规')
        elif fk == 'gross_margin_30d_ratio':
            check(_finite(fv) and -10 <= fv <= 1, '30天毛利率快照越界')
        else:
            check(_finite(fv) and fv >= 0, '快照数值不合规')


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
    check(e['stage'] in STAGES, '阶段错误')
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
    elif k == 'product_fact':
        check(p is not None and e['site'] in (*SITES, 'EU') and f in ('product', *FLOWS), '单品档案须指定商品和站点')
        _validate_product_fact(v)
    elif k == 'snapshot':
        check(p is not None and e['site'] in SITES and f in ('product', *FLOWS), '快照须指定商品和站点')
        _validate_snapshot(v)
    elif k in ('fact', 'positive', 'negative', 'reject', 'lesson', 'temporary', 'lock'):
        check(short(v) and (k == 'lesson' or p), '单品经验需指定商品且仅限脱敏摘要')
        check(k != 'temporary' or e['until'], '临时例外必须有期限')
        check(k != 'lock' or LOCK_RE.fullmatch(v), '锁格坐标错误')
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


def required_phrase(e):
    return '以后长期替换' if e['replaces'] or e['kind'] in ('policy', 'guide') else '确认共享'


def scope_tag(e):
    return ':'.join(str(e[k]) for k in ('site', 'flow', 'product', 'stage', 'until') if e[k])


def approval_card(root, key):
    check(identifier(key), '候选编号不合法')
    path = root/LOCAL/'approvals'/(key+'.json')
    check(path.is_file(), '审批卡不存在')
    return read(path)


def propose(root, kind, flow, site, value, **kwargs):
    check(kind != 'signal', '观察不能直接生效')
    e = entry(kind, flow, site, value, **kwargs)
    replay([*records(root), e])
    save(candidate(root, e['id']), e)
    h = digest(dump(e).encode())
    code, scope, phrase, issued = h[:8], scope_tag(e), required_phrase(e), e['at']
    expires = (cutoff(issued) + timedelta(hours=24)).isoformat(timespec='microseconds')
    save(root/LOCAL/'approvals'/(e['id']+'.json'), dict(
        id=e['id'], digest=h, code=code, scope=scope, kind=e['kind'],
        required_phrase=phrase, issued_at=issued, expires_at=expires,
        used_at=None, reply_template=f'{phrase} #{code} [{scope}]'), replace=True)
    return e['id']


def _verify_approval(e, meta, approval):
    if approval is None:
        raise PermissionError('未明确同意，不变更')
    if meta.get('id') != e['id'] or meta.get('used_at') is not None:
        raise PermissionError('审批卡已使用或编号不符')
    if meta.get('digest') != digest(dump(e).encode()) or meta.get('scope') != scope_tag(e) \
            or meta.get('required_phrase') != required_phrase(e):
        raise PermissionError('候选内容已变化，拒绝生效')
    if cutoff(None) > cutoff(meta['expires_at']):
        raise PermissionError('审批卡已过期')
    code, scope, phrase = meta['code'], meta['scope'], meta['required_phrase']
    if isinstance(approval, dict):
        if not set(approval) <= {'id', 'code', 'scope', 'phrase'}:
            raise PermissionError('审批字段无效')
        has_id = 'id' in approval
        has_code = 'code' in approval
        if not (has_id or has_code):
            raise PermissionError('缺审批编号或验证码')
        if (has_id and approval['id'] != e['id']) or (has_code and str(approval['code']).casefold() != code.casefold()):
            raise PermissionError('审批编号或验证码不符')
        if approval.get('scope') != scope:
            raise PermissionError('审批范围不符')
        text = approval.get('phrase')
        if not isinstance(text, str) or NEG_APPROVAL_RE.search(text):
            raise PermissionError('包含否定、引用或保留语气，不变更')
        if e['kind'] != 'temporary' and TEMP_APPROVAL_RE.search(text):
            raise PermissionError('仅本次语气不能用于共享变更')
        if text.strip() != phrase:
            raise PermissionError('确认语不匹配，不变更')
        return
    if not isinstance(approval, str):
        raise PermissionError('审批格式无效')
    text = approval.strip()
    if not text or NEG_APPROVAL_RE.search(text):
        raise PermissionError('未明确同意或包含否定引用语气，不变更')
    if e['kind'] != 'temporary' and TEMP_APPROVAL_RE.search(text):
        raise PermissionError('仅本次语气不能用于共享变更')
    code_pat = re.compile(rf'(?i)#{re.escape(code)}(?![0-9a-f])')
    id_pat = re.compile(rf'(?i)(?<![0-9a-f]){re.escape(e["id"])}(?![0-9a-f])')
    scope_token = f'[{scope}]'
    if not (code_pat.search(text) or id_pat.search(text)) or scope_token not in text:
        raise PermissionError('缺少匹配的验证码或范围标记，不变更')
    rest = code_pat.sub('', text)
    rest = id_pat.sub('', rest)
    rest = rest.replace(scope_token, '')
    if ' '.join(rest.split()) != phrase:
        raise PermissionError('确认语不匹配，不变更')


def promote(root, key, approval=None):
    path = candidate(root, key)
    check(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1 and path.stat().st_size < 4096,
          '候选必须是小型独立数据文件')
    check({p.name for p in path.parent.iterdir()} == {'card.json'}, '候选只允许一份数据，禁止脚本')
    e = validate(read(path))
    check(e['id'] == key and e['kind'] != 'signal', '候选内容错误')
    meta_path = root/LOCAL/'approvals'/(key+'.json')
    if meta_path.is_file() and read(meta_path).get('used_at') is not None:
        raise PermissionError('审批卡已使用，禁止重放')
    replay([*records(root), e])
    if not meta_path.is_file():
        raise PermissionError('缺少本机审批卡，不变更')
    _verify_approval(e, read(meta_path), approval)
    e['at'] = now()
    lock = root/LOCAL/'approval.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch(exist_ok=False)
    try:
        meta = read(meta_path)
        if meta.get('used_at') is not None:
            raise PermissionError('审批卡已使用，禁止重放')
        replay([*records(root), e])
        publish(root, e)
        meta['used_at'] = e['at']
        save(meta_path, meta, replace=True)
    finally:
        lock.unlink()
    return key
