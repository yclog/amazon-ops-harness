"""Bounded synthetic observations. Neither free text nor original numeric values travel."""
from kernel import journal as j
from tools.tables import ALIASES, NUMERIC, Table, classify_cell, safe_number

FIELDS = frozenset(ALIASES) | {'due', 'paid'}
KEYS = {'asin','ref','store','sku','msku','term','keyword','site'}
TOKENS = tuple(f'K{i}' for i in range(1, 97))
STATES = ('review','error')
SIZES = ('none','one','few','many')
VALUES = ('missing','uncached','error','invalid','other','negative','zero','positive','special','seasonal')
KINDS = {'run': STATES, 'edit': SIZES, 'outcome': ('unknown','receipt','confounded','reported')}


def validate_shared(value):
    j.check(type(value) is dict and type(value.get('type')) is str and value['type'] in KINDS, '证据类型错误')
    run = value['type'] == 'run'
    j.check(set(value) == ({'type','state','week','month'} if run else {'type','state'})
            and value['state'] in KINDS[value['type']] and len(j.dump(value).encode()) < 4096, '证据字段错误')
    for name in ('week','month') if run else ():
        rows = value[name]
        j.check(type(rows) is list and len(rows) <= 6, '证据行数错误')
        for row in rows:
            j.check(type(row) is dict and row.keys() <= FIELDS, '证据列错误')
            for field, v in row.items():
                j.check(type(v) is str and (v in VALUES or field in KEYS and v in TOKENS), '证据值错误')
    return value


def _encode(field, v, codes):
    status = classify_cell(v)
    if status != 'ok':
        return {'uncached_excel_formula':'uncached', 'excel_error_value':'error', 'missing':'missing'}[status]
    if field in KEYS:
        field_codes = codes.setdefault(field, {})
        return field_codes.setdefault(v, f'K{len(field_codes)+1}')
    if field == 'label' and v in ('新品','节日','铺货-B4'):
        return 'special'
    if field == 'seasonal' and v == '是':
        return 'seasonal'
    if field not in NUMERIC:
        return 'other'
    mode = 'ratio' if field in ('margin','month') else 'decimal' if field == 'weight' else 'money'
    n, _ = safe_number(v, mode)
    return 'invalid' if n is None else 'zero' if not n else 'negative' if n < 0 else 'positive'


def from_run(run, sample):
    codes = {}
    value = dict(type='run', state=run['state'], week=[], month=[])
    for name, part in [('week', sample), ('month', sample.get('month', {}))]:
        for row in part.get('rows', [])[:6]:
            fields = dict(zip(part.get('headers', []), row))
            value[name].append({h:_encode(h, fields[h], codes) for h in sorted(fields.keys() & FIELDS)})
    while len(j.dump(value).encode()) > 3450:
        max((value['week'],value['month']), key=len).pop()
    return validate_shared(value)


def from_edit(edit):
    count = len(edit['changes'])
    return validate_shared(dict(type='edit', state='many' if count > 5 else 'few' if count > 1 else SIZES[count]))


def from_outcome(action):
    state = 'unknown' if not action.get('receipt') else 'confounded' if action.get('confounders') else (
        'reported' if action.get('report') else 'receipt')
    return validate_shared(dict(type='outcome', state=state))


def record(root, flow, value, key, site=None):
    flow = flow if flow in (*j.FLOWS, 'allocation') else 'compare'
    e = j.entry('evidence', flow, site or 'ALL', value)
    e['id'] = j.digest(j.dump(['evidence', key, value]).encode())[:32]
    if not (root/j.EVENTS/(e['id']+'.json')).exists():
        j.publish(root, e)
    return e['id']


def reproduce(root, key):
    j.check(j.identifier(key), '证据编号错误')
    event = next((e for e in j.records(root) if e['id'] == key and e['kind'] == 'evidence'), None)
    j.check(event, '未找到结构证据')
    v = validate_shared(event['value'])
    out = dict(flow=event['flow'], evidence=v, synthetic=True, confirmed=False)
    if v['type'] != 'run':
        return out
    from tools import work
    def table(rows):
        t = Table()
        for row in rows:
            t.rows.append({k: {'missing':None, 'uncached':'#UNCACHED', 'error':'#N/A', 'zero':0,
                               'negative':-.1, 'positive':.2 if k in ('margin','month') else 1,
                               'special':'新品', 'seasonal':'是'}.get(x, x) for k,x in row.items()})
        t.headers = list(t.rows[0]) if rows else []
        return t
    week, month = table(v['week']), table(v['month'])
    week_keys, month_keys = ({(r.get('store'),r.get('site'),r.get('asin')) for r in t.rows} for t in (week,month))
    out.update(week_only=len(week_keys-month_keys), month_only=len(month_keys-week_keys))
    try:
        if not week.rows:
            out['replay_status'] = 'structure_only'
        elif event['flow'] == 'weekly_label':
            out['result'] = work.weekly(week, None, month if month.rows else None)
        elif event['flow'] in ('restock','selection'):
            out['result'] = (work.restock if event['flow'] == 'restock' else work.selection)(week)
        elif event['flow'] == 'compare':
            out['result'] = work.compare(week, None)
        elif event['flow'] == 'allocation':
            basis = next((k for k in ('weight','quantity','basis_value') if k in week.headers), 'weight')
            key = next((k for k in ('ref','sku','msku','asin') if k in week.headers), 'ref')
            sites = {r.pop('site', None) for r in week.rows}
            j.check(len(sites) <= 1, '混合站点')
            out['result'] = work.allocate(week.rows, 1, key_field=key, weight_field=basis)
        elif event['flow'] == 'sp_ads':
            result = work.ads(week, event['site'], [], stage='unconfirmed')
            result.pop('campaigns')
            out['result'] = result
    except (ValueError, TypeError):
        out['replay_status'] = 'error'
    return out
