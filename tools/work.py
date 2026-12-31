"""Pure calculations. No external writes, no customer credentials."""
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
import re
import uuid
from kernel.journal import check
from tools.tables import CODE_TOKENS, MISSING, SITE_NAMES, classify_cell, normalize_currency, number, safe_number

EVERGREEN_RE = re.compile(r'\b(?:everyday|all[- ]?year|year[- ]?round|all[- ]?season|daily\s+use)\b', re.I)
GIFT_FOR_RE = re.compile(r'(?:,|\s[-–—])?\s*\b(?:ideal|perfect|great|best|nice)?\s*(?:gift|present)s?\s+for\b.*$', re.I)
TRAILING_GIFT_CLAUSE_RE = re.compile(
    r'(?:[,;/]|\s[-–—]\s)\s*(?:ideal|perfect|great|best|thoughtful|unique|nice)?\s*'
    r'(?:[\w\'\s,&/]+?\s)?(?:gift|present)s?(?:\s+(?:idea|choice))?s?\b.*$', re.I)
MULTI_OCCASION_FOR_RE = re.compile(
    r'(?:,|\s[-–—])?\s*\bfor\b[^|]*\b(?:birthday|wedding|anniversary|everyday|daily|'
    r'all[- ]?year|year[- ]?round|rave|camping|hiking|office|commuting|bbq)\b.*$', re.I)
EVERGREEN_TRAIL_RE = re.compile(
    r'(?:,|\s[-–—])?\s*(?:\bfor\b.*$|\b(?:christmas|xmas|holiday|valentine\'?s?|easter|thanksgiving|'
    r'halloween|new\s+year\'?s?)\s+(?:gift|present)s?\b.*$)', re.I)
FESTIVAL_RE = re.compile(
    r"(?:\b(?:christmas|xmas|advent|nativity|santa|reindeer|halloween|jack-o-lantern|easter|"
    r"valentine'?s?|thanksgiving|hanukkah|new\s+year'?s?\s+eve|st\.?\s*patrick'?s?)\b|"
    r"圣诞|万圣节?|复活节|情人节|感恩节|跨年|春节|年货)", re.I)
SPECIAL_LABEL_RE = re.compile(r'(?:铺货-)?(?:B4|新品期?|节日(?:产品)?|已下架|清仓)', re.I)


def is_seasonal_title(title):
    if title in MISSING:
        return False
    text = str(title).strip()
    head = text.split('|', 1)[0].strip()
    for pat in (TRAILING_GIFT_CLAUSE_RE, GIFT_FOR_RE, MULTI_OCCASION_FOR_RE):
        m = pat.search(head)
        if m and head[:m.start()].strip():
            head = head[:m.start()].strip()
    if EVERGREEN_RE.search(text):
        m = EVERGREEN_TRAIL_RE.search(head)
        if m and head[:m.start()].strip():
            head = head[:m.start()].strip()
    return bool(FESTIVAL_RE.search(head))


def groups(table, field='asin', unique=False):
    result = defaultdict(list)
    for r in table.rows:
        table.current = r
        check(classify_cell(r.get(field)) != 'missing', '缺主键')
        if classify_cell(r[field]) != 'ok':
            r['_invalid_key'] = True
            table.warn(r)
        key = (r.get('store'), r.get('site'), str(r[field]).strip().upper())
        if unique and key in result and not r.get('_invalid_key'):
            table.warn(*result[key])
            raise ValueError('重复主键')
        if r.get('_invalid_key'):
            key = (*key, len(result))
        result[key].append(r)
    return sorted(result.items())


def item(key):
    return dict(zip(('store', 'site', 'asin'), key))


def selection(t):
    items = []
    for key, (r,) in groups(t, unique=True):
        check(not r.get('_site_mismatch'), '站点不符')
        price, err = t.safe_money(r, 'price')
        check(t.currencies <= {'CNY'}, '报价须为人民币')
        err = 'invalid_key' if r.get('_invalid_key') else err or ('missing_or_zero_quote' if not price else None)
        if err or price >= 60:
            t.warn(r)
        entry = dict(**item(key), price=price, eligible=None if err else price < 60,
                     gate_reasons=[err] if err else ['price_limit'] if price >= 60 else [])
        items.append(entry)
    return dict(items=items)


def restock(t, weeks=8, seasonal_keys=()):
    items = []
    for key, rows in groups(t):
        reasons = []
        fields = ('available', 'transfer', 'fba', 'fbm', 'reserved', 'inbound')
        values = defaultdict(list)
        seasonal = key in seasonal_keys
        if rows[0].get('_invalid_key'):
            reasons.append('invalid_key')
        for r in rows:
            t.current = r
            if r.get('_site_mismatch'):
                reasons.append('site_mismatch')
            if '#UNCACHED' in r.values():
                reasons.append('uncached_excel_formula')
            for field in ('weekly_sales', 'prev', *fields):
                if field in r or field in ('weekly_sales', 'available'):
                    n, err = safe_number(r.get(field))
                    if err:
                        reasons.append('invalid_' + field)
                        t.warn(r)
                    elif n is None:
                        reasons.append('missing_' + field)
                        t.warn(r)
                    values[field].append(n)
            raw_flag = r.get('seasonal', '否')
            flag = '否' if raw_flag in MISSING else str(raw_flag).strip().casefold()
            if flag not in ('是', '对', 'true', '1', 'yes', 'y', '否', '不是', 'false', '0', 'no', 'n'):
                reasons.append('unknown_season')
            seasonal |= flag in ('是', '对', 'true', '1', 'yes', 'y') or bool(
                re.search(r'节日|季节|圣诞|万圣|seasonal|christmas|halloween|easter', str(r.get('label') or ''), re.I)
            ) or is_seasonal_title(r.get('title')) or is_seasonal_title(r.get('product_name'))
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
            if sum(parts) > stock or (all(f in values for f in fields[1:]) and sum(parts) != stock):
                reasons.append('inventory_formula_mismatch(G24)')
            if not reasons:
                gap = max(0, weeks*sales - stock)
                if sales and 'prev' in values and sales >= 2*sum(values['prev']):
                    reasons.append('sales_spike')
        if seasonal:
            reasons.append('seasonal(G25)')
        if reasons:
            t.warn(*rows)
        items.append(dict(**item(key), raw_gap=gap, needs_human_gate=bool(reasons),
                          eligible_qty=0 if reasons else gap, review_required_qty=gap if reasons else 0,
                          inventory_check='complete' if all(f in values for f in fields[1:]) else 'partial',
                          gate_reasons=sorted(set(reasons))))
    return dict(items=items, coverage_weeks=weeks, total_eligible_qty=sum(i['eligible_qty'] for i in items),
                total_review_required_qty=sum(i['review_required_qty'] for i in items if i['review_required_qty'] is not None),
                unknown_count=sum(i['raw_gap'] is None for i in items))


def weekly(t, policy, month=None):
    if month:
        t.companion = month
    other = dict(groups(month, unique=True)) if month else {}
    rows = groups(t, unique=True)
    week_keys = {k for k, _ in rows}
    ignored = [dict(**item(k), reason='month_only') for k in sorted(set(other) - week_keys)]
    if month:
        for k in sorted(set(other) - week_keys):
            month.warn(*other[k])
    items = []
    for key, (r,) in rows:
        t.current = r
        label = r.get('label')
        sales, sales_err = safe_number(r.get('weekly_sales'))
        m, m_err = safe_number(r.get('margin'), 'ratio')
        ref = other[key][0] if (month is not None and key in other) else None
        if month is not None and ref is not None:
            month.current = ref
            m30, m30_err = safe_number(ref.get('month', ref.get('margin')), 'ratio')
        elif month is None:
            m30, m30_err = safe_number(r.get('month'), 'ratio')
        else:
            m30, m30_err = None, None
        result = None
        reasons = []
        if r.get('_site_mismatch'):
            reasons.append('site_mismatch')
        if r.get('_invalid_key'):
            reasons.append('invalid_key')
        if not reasons:
            if classify_cell(label) != 'ok':
                reasons.append('blank_orig_label(G16)' if label in MISSING else 'invalid_orig_label')
            elif SPECIAL_LABEL_RE.fullmatch(str(label)):
                result = label
            elif m is None or sales is None:
                reasons.append('invalid_or_uncached_metric')
            elif sales == 0 and m == 0:
                if policy != 'traffic' and m30:
                    result = '铺货-B3' if m30 < 0 else '铺货-B2'
                else:
                    reasons.append('zero_sales_zero_margin(G18)')
            elif policy == 'traffic':
                # Independent opt-in policy, no volume bonus or 30-day fallback.
                if sales == 0 and m > 0:
                    reasons.append('zero_sales_positive_7d_margin(G18)')
                elif sales and m:
                    result = '绿' if m >= Decimal('.20') else '黄' if m > 0 else '红'
                else:
                    reasons.append('zero_7d_margin(G18)' if m == 0 else 'missing_or_zero_30d_margin(G18)')
            elif sales == 0 and m > 0:
                reasons.append('zero_sales_positive_7d_margin(G18)')
            elif m > 0 and sales > 0:
                high = (sales >= 5 and m >= Decimal('.20')) or (sales > 20 and m > Decimal('.10'))
                result = '铺货-B1' if high else '铺货-B2'
            elif m == 0 and sales > 0:
                reasons.append('zero_7d_margin(G18)')
            elif m < 0 or sales == 0:
                if m30_err or ref and ref.get('_invalid_key'):
                    reasons.append('invalid_or_uncached_metric')
                elif m30:
                    result = '铺货-B3' if m30 < 0 else '铺货-B2'
                else:
                    reasons.append('missing_or_zero_30d_margin(G18)')
        if result is None:
            t.warn(r)
            if month is not None and ref is not None:
                month.warn(ref)
        items.append(dict(**item(key), orig_label=label, new_label=result, margin_7d_ratio=m,
                          margin_30d_ratio=m30, needs_review=result is None,
                          decision_reason='zero_sales_zero_margin(G18)' if sales == m == 0 else None,
                          gate_reasons=sorted(set(reasons))))
    return dict(items=items, review_count=sum(i['needs_review'] for i in items),
                ignored_month_only_count=len(ignored), ignored_items=ignored)


def currency(t, site):
    expected = ('GBP' if site == 'UK' else 'EUR') if site else None
    check(len(t.currencies) <= 1 and (not expected or t.currencies <= {expected}), '站点与币种不符')
    return next(iter(t.currencies), expected)


def compare(t, site):
    items = []
    for key, (r,) in groups(t, 'ref', unique=True):
        check(not r.get('_site_mismatch'), '站点不符')
        due, paid = (t.safe_money(r, x)[0] for x in ('due','paid'))
        delta = paid - due if None not in (due, paid) and not r.get('_invalid_key') else None
        if delta != 0:
            t.warn(r)
        items.append(dict(store=key[0], site=key[1] or site, ref=r['ref'], due=due, paid=paid, delta=delta,
                          needs_review=delta != 0, gate_reasons=[] if delta == 0 else
                          ['invalid_key' if r.get('_invalid_key') else 'invalid_amount' if delta is None else 'difference']))
    return dict(items=items, currency=currency(t, site))


def ads(t, site, facts, margin=None, prefix='SP', existing=(), stage=None, start=21):
    check(not any(r.get('_site_mismatch') for r in t.rows), '站点不符')
    bad, veto = set(), set()
    check(len({(r.get('site'), r.get('store'), r.get('asin')) for r in t.rows}) == 1, '请按店铺、站点和单品分组')
    for e in facts:
        if e['kind'] == 'product_fact' and isinstance(e['value'], dict):
            bad.update(e['value'].get('incompatible_keywords', []))
        if e['kind'] == 'reject':
            veto.add(e['value'].casefold())
    is_uk_mature = site == 'UK' and (stage == 'mature' or stage is None and margin is not None)
    line = None
    if is_uk_mature and margin is not None:
        line = 20 if margin < 10 else 25 if margin <= 15 else 30
    by_term = defaultdict(list)
    invalid = []
    for r in t.rows:
        t.current = r
        term = r.get('term', r.get('keyword'))
        if classify_cell(term) != 'ok' or ('asin' in r and classify_cell(r['asin']) != 'ok'):
            invalid.append(dict(term=term, alerts=['invalid_term' if classify_cell(term) != 'ok' else 'invalid_key']))
            t.warn(r)
            continue
        by_term[' '.join(str(term).casefold().split())].append(r)
    code = currency(t, site)
    eligible, pending, excluded = [], invalid, []
    for term, rows in sorted(by_term.items()):
        totals = defaultdict(list)
        for r in rows:
            t.current = r
            for k in ('clicks', 'orders', 'spend', 'sales'):
                field = 'ad_'+k if 'ad_'+k in r else k
                n = t.safe_money(r, field)[0] if k in ('spend', 'sales') else safe_number(r.get(field))[0]
                totals[k].append(n)
                if n is None:
                    t.warn(r)
            code = currency(t, site)
        stat = {k: None if None in vals else sum(vals) for k, vals in totals.items()}
        stat['term'] = term
        if term in veto or term in existing or any(re.search(r'(?<!\w)'+re.escape(x.casefold())+r'(?!\w)', term) for x in bad):
            excluded.append(stat)
            continue
        alerts = [k+'_partially_unknown' for k, v in stat.items() if v is None]
        if not code:
            alerts.append('missing_currency')
        if stat['spend'] is not None and stat['sales']:
            stat['acos_pct'] = 100*stat['spend']/stat['sales']
            if line is not None and stat['acos_pct'] > line:
                alerts.append('above_acos_limit')
            if (line is None or stage is None) and stat['acos_pct'] > Decimal('20'):
                alerts.append('unconfirmed_acos_limit(G21)')
        elif stat['spend']:
            alerts.append('spend_without_sales')
        if stat['orders'] == 0 or stat['clicks'] == 0:
            alerts.append('zero_orders' if stat['orders'] == 0 else 'zero_clicks')
        if alerts:
            t.warn(*rows)
            pending.append(dict(**stat, alerts=alerts))
        else:
            eligible.append(stat)
    campaigns = []
    assumed = is_uk_mature and stage is None
    stage_status = 'unconfirmed_assumed_mature' if assumed else stage or 'unconfirmed'
    for i in range(0, len(eligible), 10):
        for match, kw_bid in [('BROAD', 0.35), ('EXACT', 0.45)]:
            campaigns.append(dict(
                action_id=uuid.uuid4().hex,
                campaign_name=f'{prefix}-{match}-{start+len(campaigns)}', stage_status=stage_status,
                ad_type='SP_MANUAL',
                match_type=match,
                currency=code,
                bidding_strategy='fixed_bid' if is_uk_mature else None,
                daily_budget=5 if is_uk_mature else None,
                ad_group_default_bid=0.30 if is_uk_mature else None,
                keyword_bid=kw_bid if is_uk_mature else None,
                default_bid=kw_bid if is_uk_mature else None,
                placement_modifier_pct=0 if is_uk_mature else None,
                keywords=[x['term'] for x in eligible[i:i+10]],
            ))
    return dict(stage_status=stage_status, mature_assumption=assumed, currency=code, eligible_terms=eligible, pending_review_terms=pending, excluded_terms=excluded,
                campaigns=campaigns, acos_safety_line_pct=line, has_orders_col=bool({'orders','ad_orders'} & set(t.headers)))


def allocate(rows, total_amount, *, key_field='sku', weight_field='weight', currency_code=None, table=None):
    check(bool(rows), '空表')
    sites = {SITE_NAMES.get(str(r['site']).strip().upper()) for r in rows if 'site' in r}
    check((not sites or all('site' in r for r in rows)) and None not in sites and len(sites) <= 1 and not any(r.get('_site_mismatch') for r in rows), '分摊站点冲突')
    currencies = set(table.currencies) if table is not None else set()
    if currency_code not in (None, ''):
        code = normalize_currency(currency_code)
        check(code, '币种未识别')
        currencies.add(code)
    total = number(total_amount, 'money', currencies)
    check(total is not None and total > 0, '分摊总金额须为正数')
    check(len(currencies) <= 1, '混合币种')
    seen = set()
    eligible_rows, review_items = [], []
    for r in rows:
        if table is not None:
            table.current = r
        if 'currency' in r and r['currency'] not in MISSING:
            rc = normalize_currency(r['currency'])
            check(rc, '币种未识别')
            currencies.add(rc)
            check(len(currencies) <= 1, '混合币种')
        raw_k = r.get(key_field)
        check(classify_cell(raw_k) == 'ok', '主键缺失或错误')
        k = str(raw_k).strip()
        check(k not in seen, '重复主键')
        seen.add(k)
        raw_w = r.get(weight_field)
        if isinstance(raw_w, str):
            sw = raw_w.strip().upper()
            for tok, code in CODE_TOKENS:
                if sw.startswith(tok) or sw.endswith(tok):
                    currencies.add(code)
                    check(len(currencies) <= 1, '混合币种')
                    raw_w = (sw.removeprefix(tok) if sw.startswith(tok) else sw.removesuffix(tok)).strip()
                    break
        if raw_w == '#UNCACHED':
            reason = 'uncached_excel_formula'
            w = None
        else:
            w, err = safe_number(raw_w, 'decimal')
            if err:
                reason = err
            elif w is None or w <= 0:
                reason = 'missing_or_nonpositive_weight'
            else:
                reason = None
        if reason is not None:
            if table is not None:
                table.warn(r)
            rec = dict(
                sku=k, weight=w, allocated_amount=Decimal('0.00'),
                needs_review=True, needs_human_gate=True, gate_reasons=[reason],
            )
            if key_field != 'sku':
                rec[key_field] = k
            review_items.append(rec)
        else:
            eligible_rows.append((k, w, r))
    check(len(currencies) <= 1, '混合币种')
    check(eligible_rows, '无有效正数分摊基数')
    allocated_items = []
    total_cents = int((total * 100).to_integral_exact())
    total_w = sum(Fraction(w) for _, w, _ in eligible_rows)
    shares = []
    for k, w, _ in eligible_rows:
        exact = Fraction(total_cents) * Fraction(w) / total_w
        q = int(exact)
        shares.append((k, w, q, exact - q))
    leftover = total_cents - sum(q for _, _, q, _ in shares)
    order = sorted(range(len(shares)), key=lambda idx: (-shares[idx][3], -shares[idx][1], shares[idx][0]))
    cents_by_k = {shares[idx][0]: shares[idx][2] + (1 if rank < leftover else 0) for rank, idx in enumerate(order)}
    for k, w, _ in sorted(eligible_rows, key=lambda x: x[0]):
        amt = (Decimal(cents_by_k[k]) / Decimal(100)).quantize(Decimal('0.01'))
        rec = dict(
            sku=k, weight=w, allocated_amount=amt,
            needs_review=False, needs_human_gate=False, gate_reasons=[],
        )
        if key_field != 'sku':
            rec[key_field] = k
        allocated_items.append(rec)
    review_items.sort(key=lambda x: x['sku'])
    all_items = sorted([*allocated_items, *review_items], key=lambda x: x['sku'])
    total_allocated = sum((i['allocated_amount'] for i in all_items), Decimal('0.00')).quantize(Decimal('0.01'))
    check(total_allocated == total, '分摊金额未守恒')
    for rec in all_items:
        rec['provisional'] = bool(review_items)
    return dict(
        provisional=bool(review_items), currency=next(iter(currencies), None),
        total_amount=total,
        total_allocated=total_allocated,
        allocated_total=total_allocated,
        items=all_items,
        allocated_items=allocated_items,
        eligible_items=allocated_items,
        review_items=review_items,
        review_count=len(review_items),
    )
