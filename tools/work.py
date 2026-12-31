"""Pure calculations. No external writes, no customer credentials."""
from collections import defaultdict
from decimal import Decimal
import re
import uuid
from kernel.journal import check
from tools.tables import MISSING, number


def groups(table, field='asin', unique=False):
    result = defaultdict(list)
    for r in table.rows:
        table.current = r
        check(r.get(field) not in MISSING, '缺主键')
        key = (r.get('store'), r.get('site'), str(r[field]).strip().upper())
        if unique and key in result:
            table.warn(*result[key])
            raise ValueError('重复主键')
        result[key].append(r)
    return sorted(result.items())


def item(key):
    return dict(zip(('store', 'site', 'asin'), key))


def selection(t):
    items = []
    for key, (r,) in groups(t, unique=True):
        price = t.money(r, 'price')
        check(t.currencies <= {'CNY'} and price != 0, '报价须为正数人民币')
        if price is None or price >= 60:
            t.warn(r)
        items.append(dict(**item(key), price=price, eligible=None if price is None else price < 60))
    return dict(items=items)


def restock(t, weeks=8):
    items = []
    for key, rows in groups(t):
        reasons = []
        fields = ('available', 'transfer', 'fba', 'fbm', 'reserved', 'inbound')
        values = defaultdict(list)
        seasonal = False
        for r in rows:
            t.current = r
            if '#UNCACHED' in r.values():
                reasons.append('uncached_excel_formula')
            for field in ('weekly_sales', 'prev', *fields):
                if field in r or field in ('weekly_sales', 'available'):
                    n = number(r.get(field))
                    if n is None:
                        reasons.append('missing_'+field)
                        t.warn(r)
                    values[field].append(n)
            flag = str(r.get('seasonal', '否')).casefold()
            if flag not in ('是', '对', 'true', '1', 'yes', 'y', '否', '不是', 'false', '0', 'no', 'n'):
                reasons.append('unknown_season')
            seasonal |= flag in ('是', '对', 'true', '1', 'yes', 'y') or bool(
                re.search('节日|季节|圣诞|万圣|seasonal|holiday|christmas', str(r.get('label')), re.I))
        for f in fields:
            if f in values and len(set(values[f])) > 1:
                reasons.append('conflicting_inventory_snapshots')
                t.warn(rows[0], next(r for r, n in zip(rows, values[f]) if n != values[f][0]))
        gap = None
        if not reasons:
            stock = values['available'][0]
            sales = sum(values['weekly_sales'])
            parts = [values[f][0] for f in fields[1:] if f in values]
            if 'transfer' in values and values['transfer'][0] > stock:
                reasons.append('pending_transfer_exceeds_available(G24)')
            if any(f in values for f in fields[2:]) and sum(parts) != stock:
                reasons.append('inventory_formula_mismatch(G24)')
            if not reasons:
                gap = max(0, weeks*sales - stock)
                if gap and 'prev' in values and sales >= 2*sum(values['prev']):
                    reasons.append('sales_spike')
        if seasonal:
            reasons.append('seasonal(G25)')
        if reasons:
            t.warn(*rows)
        items.append(dict(**item(key), raw_gap=gap, needs_human_gate=bool(reasons),
                          eligible_qty=0 if reasons else gap, review_required_qty=gap if reasons else 0,
                          gate_reasons=sorted(set(reasons))))
    return dict(items=items, coverage_weeks=weeks, total_eligible_qty=sum(i['eligible_qty'] for i in items),
                total_review_required_qty=sum(i['review_required_qty'] for i in items if i['review_required_qty'] is not None),
                unknown_count=sum(i['raw_gap'] is None for i in items))


def weekly(t, policy, month=None):
    other = dict(groups(month, unique=True)) if month else {}
    rows = groups(t, unique=True)
    if month:
        check(other.keys() == dict(rows).keys(), '两期表存在缺行')
    items = []
    for key, (r,) in rows:
        t.current = r
        label = r.get('label')
        sales = number(r.get('weekly_sales'))
        m = number(r.get('margin'), 'ratio')
        ref = other.get(key, [r])[0]
        if month:
            month.current = ref
        m30 = number(ref.get('month', ref.get('margin') if month else None), 'ratio')
        result = None
        if label not in MISSING and '#UNCACHED' not in (*r.values(), *ref.values()):
            if re.search('B4|新品|节日|已下架|清仓', str(label)):
                result = label
            elif m is not None and sales is not None:
                if policy == 'traffic':
                    # Independent opt-in policy, no volume bonus or 30-day fallback.
                    if sales and m:
                        result = '绿' if m >= Decimal('.20') else '黄' if m > 0 else '红'
                elif m > 0 and sales:
                    high = (sales >= 5 and m >= Decimal('.20')) or (sales > 20 and m > Decimal('.10'))
                    result = '铺货-B1' if high else '铺货-B2'
                elif (m < 0 or not sales) and m30:
                    result = '铺货-B3' if m30 < 0 else '铺货-B2'
        if result is None:
            t.warn(r)
            if month:
                month.warn(ref)
        items.append(dict(**item(key), orig_label=label, new_label=result, margin_7d_ratio=m,
                          margin_30d_ratio=m30, needs_review=result is None))
    return dict(items=items, review_count=sum(i['needs_review'] for i in items))


def currency(t, site):
    expected = ('GBP' if site == 'UK' else 'EUR') if site else None
    check(len(t.currencies) <= 1 and (not expected or t.currencies <= {expected}), '站点与币种不符')
    return next(iter(t.currencies), expected)


def compare(t, site):
    items = []
    for (_, _, ref), (r,) in groups(t, 'ref', unique=True):
        due, paid = t.money(r, 'due'), t.money(r, 'paid')
        delta = paid - due if None not in (due, paid) else None
        if delta != 0:
            t.warn(r)
        items.append(dict(ref=ref, delta=delta, needs_review=delta != 0))
    return dict(items=items, currency=currency(t, site))


def ads(t, site, facts, margin=None, prefix='SP', existing=()):
    bad, veto = set(), set()
    for e in facts:
        if e['kind'] == 'product_fact':
            bad.update(e['value']['incompatible_keywords'])
        if e['kind'] == 'reject':
            veto.add(e['value'].casefold())
    line = None
    if site == 'UK' and margin is not None:
        line = 20 if margin < 10 else 25 if margin <= 15 else 30
    by_term = defaultdict(list)
    check(len({(r.get('site'), r.get('store'), r.get('asin')) for r in t.rows}) == 1, '请按店铺、站点和单品分表')
    for r in t.rows:
        t.current = r
        term = r.get('term', r.get('keyword'))
        check(term not in MISSING, '缺客户搜索词')
        by_term[' '.join(str(term).casefold().split())].append(r)
    code = currency(t, site)
    eligible, pending, excluded = [], [], []
    for term, rows in sorted(by_term.items()):
        totals = defaultdict(list)
        for r in rows:
            t.current = r
            for k in ('clicks', 'orders', 'spend', 'sales'):
                field = 'ad_'+k if 'ad_'+k in r else k
                n = t.money(r, field) if k in ('spend', 'sales') else number(r.get(field))
                totals[k].append(n)
                if n is None:
                    t.warn(r)
            code = currency(t, site)
        stat = {k: None if None in vals else sum(vals) for k, vals in totals.items()}
        stat['term'] = term
        if term in veto or term in existing or any(x.casefold() in term for x in bad):
            excluded.append(stat)
            continue
        alerts = [k+'_partially_unknown' for k, v in stat.items() if v is None]
        if not code:
            alerts.append('missing_currency')
        if stat['spend'] is not None and stat['sales']:
            stat['acos_pct'] = 100*stat['spend']/stat['sales']
            if line and stat['acos_pct'] > line:
                alerts.append('above_acos_limit')
        elif stat['spend']:
            alerts.append('spend_without_sales')
        if stat['orders'] == 0 and stat['clicks'] is not None and stat['clicks'] >= 8:
            alerts.append('zero_orders')
        if alerts:
            t.warn(*rows)
            pending.append(dict(**stat, alerts=alerts))
        else:
            eligible.append(stat)
    campaigns = []
    for i in range(0, len(eligible), 10):
        for match, bid in [('BROAD', .35), ('EXACT', .45)]:
            campaigns.append(dict(action_id=uuid.uuid4().hex, campaign_name=f'{prefix}-{match}-{21+i//10}',
                                  match_type=match, currency=code, daily_budget=5 if site == 'UK' else None,
                                  default_bid=bid if site == 'UK' else None,
                                  keywords=[x['term'] for x in eligible[i:i+10]]))
    return dict(currency=code, eligible_terms=eligible, pending_review_terms=pending, excluded_terms=excluded,
                campaigns=campaigns, acos_safety_line_pct=line, has_orders_col=bool({'orders','ad_orders'} & set(t.headers)))
