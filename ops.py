"""One operational entry. All results are drafts, all runs leave a local trace."""
import argparse
import html
import json
import math
import re
import sys
import uuid
from pathlib import Path

from kernel import journal as j, excel, release_gate
from tools import work, review, sync, evidence
from tools.tables import Table, SITE_NAMES, normalize_currency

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
    return dict(output=deliver(root, a, run, data), changes=changes,
                warnings=['仅校验单元格值、公式及合并区域。复杂图形、签名、外链和公式缓存请用原件复核并重新计算。'])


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


def _only(names, options, hint):
    matches = set(names) & set(options.split())
    j.check(len(matches) == 1, '缺列或多列歧义，请指定 '+hint)
    return matches.pop()


def _run_allocation(a, t):
    j.check(a.input, '缺输入表')
    inp, total, currency = Path(a.input), a.total, a.currency
    if inp.suffix.lower() == '.json':
        payload = j.read(inp)
        spec = payload.get('inputs', payload)
        rows = list(spec.get('items', [])) + list(spec.get('zero_weight_items', []))
        if 'zero_weight_item' in spec:
            rows.append(spec['zero_weight_item'])
        if total is None:
            total = spec[_only(spec, 'total_freight total_duty total_tax total_fee total_cost total_amount total amount', '--total')]
        j.check(not currency or not spec.get('currency') or normalize_currency(currency) ==
                normalize_currency(spec['currency']), '混合币种')
        currency = currency or spec.get('currency')
        fields = {k for r in rows for k in r}
        key, weight = a.allocate or (
            _only(fields, 'sku msku asin ref product_id item_id id', '--allocate'),
            _only(fields, 'chargeable_kg weight weight_kg value declared_value basis_value basis cbm volume qty quantity', '--allocate'))
        j.check(key != weight and {key,weight} <= fields, '分摊列无效')
        t.rows = [dict(ref=r.get(key), weight=r.get(weight), currency=r.get('currency'),
                       site=r.get('site', spec.get('site',a.site))) for r in rows]
        t.headers = ['ref','weight','currency','site']
        for row in t.rows:
            if row['site'] is None:
                del row['site']
            else:
                site = SITE_NAMES.get(str(row['site']).strip().upper())
                j.check(site and (not a.site or site == a.site) and
                        (not spec.get('site') or site == SITE_NAMES.get(str(spec['site']).upper())), '站点不符')
        result = work.allocate(t.rows, total, key_field='ref', currency_code=currency, table=t)
        if key in ('asin','msku','id','product_id','item_id'):
            for rec in result['items']:
                rec[key] = rec['ref']
        return result
    j.check(total is not None, '分摊须提供 --total 总金额')
    t.read(inp, a.site, a.sheet, a.allocate, a.header_row)
    key = _only(t.headers, 'sku msku asin ref', '--allocate')
    weight = _only(t.headers, 'weight basis_value quantity', '--allocate')
    return work.allocate(t.rows, total, key_field=key, weight_field=weight, currency_code=currency, table=t)


def _scoped(events, a, rows, asin, stage, multi):
    scope = j.scoped_events(events, a.flow, a.site, stage)
    store = rows[0].get('store')
    matches = {e['product'] for e in scope if e['product'] and (
        e['product'].upper() == asin or e['kind'] == 'product_fact' and isinstance(e['value'], dict)
        and asin and str(e['value'].get('asin') or '').upper() == asin
        and (not store or e['value'].get('store') in (None, store)))}
    j.check(len(matches) <= 1, '商品对应多个档案')
    product = next(iter(matches), asin)
    if not multi and a.product_id:
        j.check(not matches or a.product_id == product, '指定商品与表格不符')
        product = a.product_id
    facts = [e for e in scope if not e['product'] or e['product'] == product]
    profiles = [e['value'] for e in facts if e['kind'] == 'product_fact' and isinstance(e['value'], dict)]
    for profile in profiles:
        j.check(not asin or not profile.get('asin') or profile['asin'].upper() == asin, '档案商品不符')
        j.check(not rows[0].get('store') or not profile.get('store') or profile['store'] == rows[0]['store'], '档案店铺不符')
    return product, facts, profiles


def _ads(root, a, t, run, events):
    grouped = {}
    for r in t.rows:
        key = r.get('store'), str(r.get('asin') or '').upper()
        grouped.setdefault(key, []).append(r)
    known = []
    if a.existing:
        path = Path(a.existing)
        if path.suffix.lower() in ('.xlsx','.xlsm','.csv'):
            known = Table().read(path, a.site, flow='existing')
        else:
            for line in path.read_text(encoding='utf-8-sig').splitlines():
                is_campaign = re.search(r'-(?:broad|exact|auto|asin)-\d+$', line.strip(), re.I)
                known.append(dict(campaign=line) if is_campaign else dict(term=line))
    results, multi, serial = [], len(grouped) > 1, 21
    for (store, asin), rows in sorted(grouped.items()):
        stages = {r['stage'] for r in rows if r.get('stage')}
        j.check(len(stages) <= 1 and stages <= set(j.STAGES), '商品阶段冲突')
        stage = next(iter(stages), None)
        if not multi:
            j.check(not stage or not a.stage or stage == a.stage, '指定阶段与表格冲突')
            stage = stage or a.stage
        product, facts, profiles = _scoped(events, a, rows, asin or None, stage, multi)
        lifecycle = {v['lifecycle_stage'] for v in profiles if v.get('lifecycle_stage')}
        j.check(len(lifecycle) <= 1 and (not stage or not lifecycle or stage in lifecycle), '档案阶段冲突')
        if not stage and lifecycle:
            stage = lifecycle.pop()
            product, facts, profiles = _scoped(events, a, rows, asin or None, stage, multi)
        j.check(a.stage != 'launch' or stage in (None, 'launch'), '新品阶段与行内阶段冲突')
        if multi and not stage:
            stage = 'unconfirmed'
        terms = set()
        for row in known:
            if row.get('_site_mismatch') or row.get('store') not in (None, store):
                continue
            if row.get('asin') and str(row['asin']).upper() != (asin or str(product).upper()):
                continue
            term = row.get('term') or row.get('keyword')
            if term:
                terms.add(' '.join(str(term).casefold().split()))
            match = re.search(r'-(\d+)$', str(row.get('campaign') or '').strip())
            if match:
                serial = max(serial, int(match[1])+1)
        snaps = [e for e in facts if e['kind'] == 'snapshot' and e.get('stage') in (None, stage)]
        margin, warnings = (None if multi else a.margin), []
        if snaps:
            snap = max(snaps, key=lambda e: (e['value']['observed_date'], e['at']))['value']
            if (j.cutoff(None).date() - j.date.fromisoformat(snap['observed_date'])).days > 14:
                warnings.append('库存或毛利快照超过14天，需更新')
            else:
                if snap.get('days_of_cover', 10) < 10:
                    warnings.append('覆盖不足10天，暂停扩大预算')
                if margin is None and 'gross_margin_30d_ratio' in snap:
                    margin = 100*snap['gross_margin_30d_ratio']
        j.check(margin is None or math.isfinite(margin), '无效毛利率')
        part = Table()
        part.headers, part.rows = t.headers, rows
        result = work.ads(part, a.site, facts, margin, a.prefix, terms, stage=stage, start=serial)
        serial += len(result['campaigns'])
        if result['mature_assumption'] or stage == 'unconfirmed':
            warnings.append('阶段未确认，试算不得直接投放')
        if warnings:
            t.warn(rows[0])
        t.warn(*part.bad)
        result.update(product=product, asin=asin, store=store, warnings=warnings)
        for bucket in ('eligible_terms','excluded_terms','pending_review_terms','campaigns'):
            for entry in result[bucket]:
                entry.update(asin=asin, store=store, stage_status=result['stage_status'])
        results.append(result)
    out = results[0] if not multi else dict(groups=results, currency=results[0]['currency'], stage_status='grouped',
        acos_safety_line_pct=None, **{k:[x for r in results for x in r[k]]
        for k in ('eligible_terms','pending_review_terms','excluded_terms','campaigns','warnings')})
    for campaign in out['campaigns']:
        j.save(root/j.LOCAL/'actions'/(campaign['action_id']+'.json'),
               dict(at=j.now(), run=run, site=a.site, product=campaign['asin'] or a.product_id, draft=campaign))
    return out


def business(root, a, t, run):
    if a.flow in j.FLOWS:
        j.check(a.site, '须指定站点，避免套用其他站点规则')
    events = j.active_events(root)
    facts = [e for e in j.scoped_events(events, a.flow, a.site, a.stage)
             if not e['product'] or e['product'] == a.product_id]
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
    t.read(a.input, a.site, a.sheet, recipe or a.compare, a.header_row, a.flow)
    if a.flow == 'selection':
        return work.selection(t)
    if a.flow == 'restock':
        groups = work.groups(t)
        seasonal = set()
        for key, rows in groups:
            if not rows[0].get('_site_mismatch') and not rows[0].get('_invalid_key'):
                _, _, profiles = _scoped(events, a, rows, key[2], a.stage, len(groups) > 1)
                if any(v.get('is_seasonal') for v in profiles):
                    seasonal.add(key)
        return work.restock(t, policy or 8, seasonal)
    if a.flow == 'weekly_label':
        month = None
        if a.month:
            month = t.companion = Table()
            month.read(a.month, a.site, a.month_sheet, flow='month')
        return work.weekly(t, policy, month)
    if a.flow == 'sp_ads':
        return _ads(root, a, t, run, events)
    return work.compare(t, a.site)


def decision_points(triggers):
    prompts = {
        '大幅手改': ('这些调整适用于哪些商品和阶段？', '只记观察，避免把单次手改变成长期规则。'),
        '新流程': ('按什么单位、主键和范围核算？', '先按单站点样表试算，避免混用口径。'),
        'G16': ('空白原标是漏导还是尚未打标？', '先保留空白，避免覆盖人工标签。'),
        'G18': ('零值能否用已匹配的月毛利复核？', '缺有效依据的行先待核，避免误分级。'),
        'G21': ('该商品阶段的安全线已核定吗？', '先隔离高费率词，避免套用其他阶段预算。'),
        'G24': ('库存分项统计时点和范围一致吗？', '先核对分项，避免重复扣减。'),
        'G25': ('到货日是否早于销售截止日？', '先单列季节品，避免截止后积压。'),
        '阶段或快照待核': ('阶段和库存快照仍适用吗？', '更新依据后再决定预算，避免误投。'),
        '待核': ('异常项有可复核的原始依据吗？', '保留异常项，核实口径后再采用。')}
    keys = list(dict.fromkeys(triggers)) or ['待核']
    questions = [dict(trigger=k, question=prompts[k][0], recommendation='➡️ 推荐答案 '+prompts[k][1])
                 for k in keys if k in prompts][:3]
    return dict(triggers=keys, max_questions=3, questions=questions, defer='先按推荐出待核草案，未决项标待核')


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
            out['output'] = deliver(root, a, run, excel.report(rows, out.get('campaigns')))
        reasons = sorted({reason for item in out.get('items', []) for reason in item.get('gate_reasons', [])})
        reasons += sorted({reason for item in out.get('pending_review_terms', []) for reason in item['alerts']})
        state.update(state='review' if t.bad else 'ok', reason=', '.join(reasons) or '需复核', rows=len(t.rows))
        out.setdefault('product', None if out.get('groups') else a.product_id)
        out.update(status='draft_pending_human_approval', run=run, site=a.site)
    except Exception as exc:
        state.update(state='error', reason=type(exc).__name__, detail=str(exc))
        out = dict(error=str(exc), run=run)
    if state['state'] != 'ok':
        sample = Path('memory/runtime/samples')/(run+'.json')
        sample_data = t.sample(state['state'] == 'error')
        if a.flow == 'listing':
            sample_data.update(locks=bool(a.lock), description_chars=len(a.description),
                            search_bytes=len(a.search_terms.encode()), patch=bool(a.updates))
        j.save(root/sample, sample_data)
        flow = 'allocation' if a.allocate or a.flow == 'freight_allocation' else a.flow
        out['evidence_id'] = evidence.record(root, flow, evidence.from_run(state, sample_data), run, a.site)
        out['sample'] = state['sample'] = sample.as_posix()
    triggers = sorted(set(re.findall(r'G(?:0[1-9]|1[0-9]|2[0-5])', state['reason'])))
    if a.compare or a.allocate and a.flow != 'freight_allocation':
        triggers.append('新流程')
    if out.get('mature_assumption') or a.flow == 'sp_ads' and out.get('warnings'):
        triggers.append('阶段或快照待核')
    if triggers or state['state'] != 'ok':
        out['decision_points'] = decision_points(triggers)
    j.save(path, state, replace=True)
    j.signal(root, a.flow, state['state'], a.site, run)
    return out


def main(root=ROOT):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('flow')
    p.add_argument('input', nargs='?')
    p.add_argument('--site', choices=j.SITES)
    for name in ('product-id', 'month-sheet', 'as-of', 'sheet', 'month', 'output', 'updates',
                 'task', 'existing', 'report', 'receipt', 'approval', 'currency', 'total'):
        p.add_argument('--'+name)
    p.add_argument('--stage', choices=j.STAGES[1:])
    p.add_argument('--header-row', type=int)
    p.add_argument('--days', type=int, default=14)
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
        result = review.review(root, a.days)
        if result['large_edits']:
            result['decision_points'] = decision_points(['大幅手改'])
        return result
    if a.flow == 'reproduce':
        return evidence.reproduce(root, a.input)
    if a.flow == 'validate':
        return release_gate.validate(root, a.input)
    if a.flow == 'release':
        return release_gate.apply_with_rollback(root, a.input)
    if a.flow == 'rollback':
        return release_gate.rollback(root, a.input)
    if a.flow == 'recover':
        return release_gate.recover(root)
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
        sys.exit(2 if isinstance(result, dict) and ('error' in result or result.get('ok') is False or result.get('applied') is False) else 0)
    except Exception as exc:
        print(json.dumps(dict(error=str(exc)), ensure_ascii=False))
        sys.exit(2)
