"""One operational entry. All results are drafts, all runs leave a local trace."""
import argparse
import html
import json
import math
import re
import sys
import uuid
from pathlib import Path

from kernel import journal as j, excel
from tools import work, review, sync
from tools.tables import Table

ROOT = Path(__file__).resolve().parent


def listing(root, a, facts, run):
    if not a.input:
        j.check(not a.output, '仅校验文案时不写表')
        desc = a.description
        j.check(desc or a.search_terms, '缺文案')
        j.check(len(a.search_terms.encode()) <= 249, '搜索词超过 249 字节')
        rendered = ''.join(f'<p>{html.escape(x.strip())}</p>' for x in desc.splitlines() if x.strip())
        if desc:
            parts = re.split(r'(?im)^\s*(?:how to use|important notes)[:： ]*$', desc)
            j.check(len(parts) == 3 and all(x.strip() for x in parts) and len(rendered) <= 2000
                    and 'how to use' in desc.lower() and 'important notes' in desc.lower(), '长描章节或长度错误')
        return dict(html=rendered)
    locks = [s for s in a.lock.split(',') if s]
    for fact in facts:
        if fact['kind'] == 'product_fact' and isinstance(fact['value'], dict):
            locks.extend(fact['value'].get('locked_cells', []))
        if fact['kind'] == 'lock':
            locks.append(fact['value'])
    j.check(locks or a.product_id and any(x['kind'] == 'product_fact' for x in facts), '请提供已核对的锁格或本品档案')
    j.check(a.output and a.updates, '缺新文件名或修改内容')
    updates = j.loads(a.updates) if a.updates.lstrip().startswith('{') else j.read(Path(a.updates))
    data, changes = excel.patch(Path(a.input), updates, locks, a.sheet)
    return dict(output=deliver(root, a, run, data), changes=changes)


def deliver(root, a, run, data):
    out = (root/a.output).resolve()
    j.check(out.is_relative_to(root/'outputs') and out.suffix.lower() == '.xlsx', '只能交付到 outputs 下的新表')
    snap = root/j.LOCAL/'snapshots'/(run+'.xlsx')
    snap.parent.mkdir(parents=True, exist_ok=True)
    with snap.open('xb') as f:
        f.write(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('xb') as f:
        f.write(data)
    j.save(root/j.LOCAL/'deliveries'/(run+'.json'), dict(flow=a.flow, path=out.relative_to(root).as_posix()))
    return str(out)


def _run_allocation(a, t):
    j.check(a.input, '缺输入表')
    inp = Path(a.input)
    if inp.suffix.lower() == '.json':
        payload = j.read(inp)
        spec = payload.get('inputs', payload) if isinstance(payload, dict) else {}
        rows = list(spec.get('items', []))
        if isinstance(spec.get('zero_weight_item'), dict):
            rows.append(spec['zero_weight_item'])
        if isinstance(spec.get('zero_weight_items'), list):
            rows.extend(spec['zero_weight_items'])
        total_val = a.total
        if total_val is None and isinstance(spec, dict):
            for tk in ('total_freight', 'total_duty', 'total_tax', 'total_fee',
                       'total_cost', 'total_amount', 'total', 'amount'):
                if tk in spec and spec[tk] is not None:
                    total_val = spec[tk]
                    break
            if total_val is None:
                for tk, tv in spec.items():
                    if (tk.startswith('total_') or tk.endswith('_total')) and tv is not None:
                        total_val = tv
                        break
        curr = a.currency or (spec.get('currency') if isinstance(spec, dict) else None)
        if a.allocate:
            key_field, weight_field = a.allocate
        else:
            key_field = next((k for k in ('sku', 'msku', 'asin', 'ref', 'product_id', 'item_id', 'id')
                              if any(isinstance(r, dict) and k in r for r in rows)), None)
            if key_field is None:
                key_field = next((k for r in rows if isinstance(r, dict) for k in r
                                  if k not in ('currency', 'site', 'store')), 'sku')
            weight_field = next((k for k in ('chargeable_kg', 'weight', 'weight_kg', 'value', 'declared_value',
                                             'basis_value', 'basis', 'cbm', 'volume', 'qty', 'quantity')
                                 if any(isinstance(r, dict) and k in r for r in rows)), None)
            if weight_field is None:
                weight_field = next((k for r in rows if isinstance(r, dict) for k in r
                                     if k not in (key_field, 'currency', 'site', 'store')), 'weight')
        t.rows = rows
        t.headers = [key_field, weight_field]
        return work.allocate(rows, total_val, key_field=key_field, weight_field=weight_field, currency_code=curr, table=t)
    j.check(a.total is not None, '分摊须提供 --total 总金额')
    if a.allocate:
        t.read(a.input, a.site, a.sheet, a.allocate)
        key_field, weight_field = 'ref', 'weight'
    else:
        t.read(a.input, a.site, a.sheet)
        key_field = next((k for k in ('sku', 'msku', 'asin', 'ref') if k in t.headers), 'sku')
        weight_field = next((k for k in ('weight', 'basis_value') if k in t.headers), 'weight')
    return work.allocate(t.rows, a.total, key_field=key_field, weight_field=weight_field, currency_code=a.currency, table=t)


def business(root, a, t, run):
    if a.flow in j.FLOWS:
        j.check(a.site, '须指定站点，避免套用其他站点规则')
    facts = j.context(root, a.flow, a.site, a.product_id, a.stage)
    policy = next((e['value'] for e in facts if e['kind'] == 'policy'), None)
    if a.flow == 'listing':
        return listing(root, a, facts, run)
    if a.flow == 'freight_allocation' or a.allocate:
        return _run_allocation(a, t)
    recipe = next((e['value'] for e in facts if e['kind'] == 'recipe'), None)
    if a.flow not in j.FLOWS:
        if not recipe:
            j.signal(root, a.flow, 'explore', a.site)
        if a.compare:
            j.entry('recipe', a.flow, a.site, a.compare)
        j.check(a.site and (recipe or a.compare), '新对账需明确站点、主键、应付、实付列')
        j.check(not recipe or not a.compare, '不能临时覆盖正式对账')
    j.check(a.input, '缺输入表')
    t.read(a.input, a.site, a.sheet, recipe or a.compare)
    if a.flow == 'selection':
        return work.selection(t)
    if a.flow == 'restock':
        return work.restock(t, policy or 8)
    if a.flow == 'weekly_label':
        month = None
        if a.month:
            month = t.companion = Table()
            month.read(a.month, a.site)
        return work.weekly(t, policy, month)
    if a.flow == 'sp_ads':
        existing = Path(a.existing).read_text(encoding='utf-8-sig').casefold().splitlines() if a.existing else []
        snaps = [e for e in facts if e['kind'] == 'snapshot' and isinstance(e['value'], dict)
                 and e['value'].get('observed_date')]
        snapshot = max(snaps, key=lambda e: (e['value']['observed_date'], e['at']))['value'] if snaps else {}
        margin = a.margin
        warnings = []
        if snapshot:
            age = (j.cutoff(None).date() - j.date.fromisoformat(snapshot['observed_date'])).days
            if age > 14:
                warnings.append('库存或毛利快照超过14天，需更新')
            else:
                if snapshot.get('days_of_cover', 10) < 10:
                    warnings.append('覆盖不足10天，暂停扩大预算')
                if margin is None and 'gross_margin_30d_ratio' in snapshot:
                    margin = 100*snapshot['gross_margin_30d_ratio']
        j.check(margin is None or math.isfinite(margin), '无效毛利率')
        result = work.ads(t, a.site, facts, margin, a.prefix, existing, stage=a.stage)
        result['warnings'] = warnings
        if warnings:
            t.warn(t.rows[0])
        for campaign in result['campaigns']:
            j.save(root/j.LOCAL/'actions'/(campaign['action_id']+'.json'),
                   dict(at=j.now(), run=run, site=a.site, product=a.product_id, draft=campaign))
        return result
    return work.compare(t, a.site)


def execute(root, a):
    run = uuid.uuid4().hex
    local = root/j.LOCAL
    state = dict(id=run, at=j.now(), flow=a.flow, task=a.task or run, state='started',
                 build=(root/'BUILD').read_text().strip() if (root/'BUILD').exists() else 'dev')
    path = local/'runs'/(run+'.json')
    j.save(path, state)
    t = Table()
    try:
        out = business(root, a, t, run)
        if a.output and a.flow != 'listing':
            rows = out.get('items')
            if rows is None:
                rows = [dict(bucket=b, **r) for b in ('eligible_terms','pending_review_terms','excluded_terms')
                        for r in out[b]]
            out['output'] = deliver(root, a, run, excel.report(rows))
        reasons = sorted({reason for item in out.get('items', []) for reason in item.get('gate_reasons', [])})
        reasons += sorted({reason for item in out.get('pending_review_terms', []) for reason in item['alerts']})
        state.update(state='review' if t.bad else 'ok', reason=', '.join(reasons) or '需复核', rows=len(t.rows))
        out.update(status='draft_pending_human_approval', run=run, site=a.site, product=a.product_id)
    except Exception as exc:
        state.update(state='error', reason=type(exc).__name__, detail=str(exc))
        out = dict(error=str(exc), run=run)
    if state['state'] != 'ok':
        sample = Path('memory/runtime/samples')/(run+'.json')
        evidence = t.sample(state['state'] == 'error')
        if a.flow == 'listing':
            evidence.update(locks=bool(a.lock), description_chars=len(a.description),
                            search_bytes=len(a.search_terms.encode()), patch=bool(a.updates))
        j.save(root/sample, evidence)
        out['sample'] = state['sample'] = sample.as_posix()
    j.save(path, state, replace=True)
    j.signal(root, a.flow, state['state'], a.site, run)
    return out


def main(root=ROOT):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('flow')
    p.add_argument('input', nargs='?')
    p.add_argument('--site', choices=j.SITES)
    for name in ('product-id', 'stage', 'as-of', 'sheet', 'month', 'output', 'updates',
                 'task', 'existing', 'report', 'receipt', 'approval', 'currency', 'total'):
        p.add_argument('--'+name)
    p.add_argument('--compare', nargs=3)
    p.add_argument('--allocate', nargs=2)
    p.add_argument('--margin', type=float)
    p.add_argument('--prefix', default='SP')
    p.add_argument('--description', default='')
    p.add_argument('--search-terms', default='')
    p.add_argument('--lock', default='')
    p.add_argument('--confounder', action='append', default=[])
    a = p.parse_args()
    if a.flow == 'capture':
        return review.capture.hook(root, j.loads(sys.stdin.buffer.read()))
    j.check(not a.as_of or a.flow == 'context', '历史时点仅支持 context 查询')
    if a.flow == 'context':
        return j.context(root, a.input, a.site, a.product_id, a.stage, a.as_of)
    if a.flow == 'review':
        return review.review(root)
    if a.flow == 'sync':
        return sync.sync(root)
    if a.flow == 'init':
        key = j.propose(root, **j.loads(a.input))
        return j.approval_card(root, key)
    if a.flow == 'promote':
        approval = j.loads(a.approval) if isinstance(a.approval, str) and a.approval.lstrip().startswith('{') else a.approval
        return j.promote(root, a.input, approval)
    if a.flow == 'decision':
        return review.decision(root, a.input, a.receipt, a.confounder, a.report)
    j.check(re.fullmatch('[a-z][a-z_]{1,31}', a.flow), '流程名应为英文小写和下划线')
    j.check(not a.compare or a.flow not in j.FLOWS, '不能覆盖现有入口')
    j.check(not a.allocate or a.flow not in j.FLOWS, '不能覆盖现有入口')
    return execute(root, a)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf8')
    try:
        result = main()
        print(json.dumps(result, ensure_ascii=False, default=float, allow_nan=False))
        sys.exit(2 if isinstance(result, dict) and 'error' in result else 0)
    except Exception as exc:
        print(json.dumps(dict(error=str(exc)), ensure_ascii=False))
        sys.exit(2)
