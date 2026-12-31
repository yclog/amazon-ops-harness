"""One strict reader for all exports. Preserve positional headers until ambiguity checks pass."""
import csv
import math
from itertools import chain, islice
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from kernel.journal import SITES, check

ALIASES = {
    'store': '店铺', 'site': '站点 国家', 'asin': 'asin',
    'title': '标题 商品标题 title product_title',
    'product_name': '品名 产品名称 商品名称 中文品名 英文品名',
    'price': '报价 采购价',
    'weekly_sales': '周销 周销量 近7天销量 7天销量 销量 sales_7d',
    'prev': '前周销量 上周销量 前7天销量 prev_weekly_sales',
    'available': '可用 可用库存 总可用',
    'transfer': '待调仓 fba待调仓 调仓中 pending_transfer',
    'fba': 'fba可售 fba_sellable', 'fbm': 'fbm可售 fbm_sellable',
    'reserved': '预留 fba预留', 'inbound': '入库中 fba入库中 在途',
    'seasonal': '季节品 is_seasonal',
    'label': '原标签 listing标签 标签 标签1 orig_label tag',
    'margin': '近7天利润 毛利率 7天毛利率 margin_7d',
    'month': '30天毛利率 近30天利润 margin_30d',
    'term': '客户搜索词 用户搜索词 买家搜索词 搜索词 customer_search_term search_term',
    'keyword': '关键词', 'clicks': '点击 点击量', 'spend': '花费 广告花费 支出',
    'ad_sales': '广告销售额 7天广告销售额', 'sales': '销售额',
    'orders': '订单 订单量', 'ad_orders': '广告订单 广告订单量 7天广告订单',
    'currency': '币种 货币 结算币种 currency curr currency_code',
    'sku': 'sku', 'campaign': '广告活动 广告活动名称 campaign_name', 'stage': '阶段 生命周期 lifecycle_stage',
    'quantity': '数量 qty',
    'msku': 'msku',
    'ref': '单号 货件号 ref',
    'weight': 'chargeable_kg 计费重 计费重量 重量 实重 毛重 weight weight_kg cbm volume 体积 材积',
    'basis_value': 'value declared_value 货值 申报价值 申报金额 分摊基数 basis',
}
NAMES = {word: key for key, words in ALIASES.items() for word in [key, *words.split()]}
NUMERIC = set(ALIASES) - set('store site asin title product_name seasonal label term keyword currency sku msku ref campaign stage'.split()) | {'due','paid'}
MISSING = (None, '', '-', '--', '#UNCACHED')
CODES = {
    '€': 'EUR', '£': 'GBP', '¥': 'CNY', '￥': 'CNY', '$': 'USD',
    'EUR': 'EUR', 'GBP': 'GBP', 'CNY': 'CNY', 'RMB': 'CNY', 'USD': 'USD',
    '欧元': 'EUR', '英镑': 'GBP', '人民币': 'CNY', '美元': 'USD',
}
CODE_TOKENS = sorted(CODES.items(), key=lambda kv: -len(kv[0]))
SITE_NAMES = {
    'UK': 'UK', 'GB': 'UK', '英国': 'UK',
    'DE': 'DE', '德国': 'DE',
    'FR': 'FR', '法国': 'FR',
    'ES': 'ES', '西班牙': 'ES',
    'IT': 'IT', '意大利': 'IT',
}
FOOTER_TOKENS = {'合计', '总计', '汇总', '小计', 'total', 'grand total', 'subtotal', 'sum'}
ERROR_TOKENS = {'#N/A', '#VALUE!', '#REF!', '#DIV/0!', '#NAME?', '#NUM!', '#NULL!', 'N/A', 'NA'}


def classify_cell(value):
    text = str(value).strip().upper()
    if text == '#UNCACHED':
        return 'uncached_excel_formula'
    if text in ERROR_TOKENS or text in ('#SPILL!', '#CALC!', '#FIELD!', '#GETTING_DATA'):
        return 'excel_error_value'
    return 'missing' if value is None or text in MISSING else 'ok'


def infer_store_site(store_val):
    if store_val in MISSING:
        return None
    m = re.search(r'[-_\s](UK|DE|FR|IT|ES)$', str(store_val).strip(), re.I)
    return m.group(1).upper() if m else None


def normalize_currency(raw):
    text = str(raw).strip()
    return CODES.get(text.upper(), CODES.get(text))


def number(value, mode='count', currencies=None):
    if value in MISSING:
        return None
    check(not isinstance(value, bool), '数字格式错误')
    pct = False
    if isinstance(value, (int, float)):
        check(math.isfinite(value), '数字格式错误')
        s = format(Decimal(str(value)), 'f')
    else:
        s = str(value).strip().upper()
        if mode == 'money':
            for token, code in CODE_TOKENS:
                if s.startswith(token) or s.endswith(token):
                    if currencies is not None:
                        currencies.add(code)
                    s = (s.removeprefix(token) if s.startswith(token) else s.removesuffix(token)).strip()
                    break
            if currencies is not None:
                check(len(currencies) <= 1, '混合币种')
        if mode == 'money':
            check(not re.fullmatch(r'0,\d{3}', s), '小数位数不明')
        if mode == 'decimal':
            check(not re.fullmatch(r'-?\d{1,3},\d{3}', s), '重量小数位数不明')
        pct = mode == 'ratio' and s.endswith('%')
        if pct:
            s = s[:-1].strip()
        if re.fullmatch(r'-?\d{1,3}(,\d{3})+(\.\d+)?', s) and mode != 'ratio':
            s = s.replace(',', '')
        elif re.fullmatch(r'-?\d{1,3}(\.\d{3})+,\d+', s):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '.')
    check(re.fullmatch(r'-?\d+(\.\d+)?', s) and len(s) <= 64, '数字格式错误')
    n = Decimal(s)
    if mode == 'ratio':
        n = n/100 if pct else n
        check(n <= 1, '毛利率缺百分号或超过 100%')
        return n
    check(n >= 0, '负数需复核')
    if mode == 'decimal':
        return n
    if mode == 'money':
        check(n == n.quantize(Decimal('.01')), '金额精度异常')
        return n
    check(n == int(n), '数量必须是整数')
    return int(n)


def safe_number(value, mode='count', currencies=None):
    if value == '#UNCACHED':
        return None, 'uncached_excel_formula'
    if value in MISSING:
        return None, None
    if isinstance(value, str) and value.strip().upper() in ERROR_TOKENS:
        return None, 'excel_error_value'
    try:
        return number(value, mode, currencies), None
    except (ValueError, InvalidOperation) as exc:
        if '币种' in str(exc):
            raise
        return None, 'invalid_number'


def locate_header(rows, recipe=None, header_row=None, flow=None):
    if header_row is not None:
        check(1 <= header_row <= len(rows), '表头行越界')
        return header_row
    found = []
    for i, row in enumerate(rows[:12], 1):
        names = {str(x or '').strip().casefold() for x in row}
        keys = {NAMES.get(x.replace(' ', '_')) for x in names} - {None}
        if recipe:
            match = all(x.strip().casefold() in names for x in recipe)
        elif flow == 'existing':
            match = keys & {'campaign', 'term', 'keyword'}
        elif flow == 'month':
            match = 'asin' in keys and (keys & {'month', 'margin'}) and 'label' not in keys
        else:
            required = {'sp_ads': {'term','keyword'}, 'weekly_label': {'label','weekly_sales'},
                        'selection': {'price'}, 'restock': {'available','weekly_sales'}}
            match = len(keys) >= 2 and keys & {'asin','sku','msku','ref','term','keyword','campaign'}
            if flow == 'selection' and 'asin' in keys and 'price' not in keys:
                match = keys == {'asin'} or bool(keys & {'site','store','title','sku','msku'})
            elif flow in required:
                match = match and keys & required[flow] and (flow == 'sp_ads' or 'asin' in keys)
        if match:
            found.append(i)
    check(len(found) == 1, '表头缺失或歧义，请指定 --header-row')
    return found[0]


def resolve_sheet(path, sheet=None, recipe=None, header_row=None, flow=None):
    if path.suffix.lower() == '.csv':
        check(not sheet, 'CSV 无工作表')
        return None
    check(path.suffix.lower() in ('.xlsx', '.xlsm'), '仅支持 CSV 或 Excel')
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True)
    try:
        if sheet or len(book.sheetnames) == 1:
            check(not sheet or sheet in book.sheetnames, '找不到指定工作表')
            return sheet or book.sheetnames[0]
        candidates = []
        for ws in book:
            rows = list(islice(ws.values, header_row or 12))
            try:
                locate_header(rows[header_row-1:] if header_row else rows, recipe, flow=flow)
                candidates.append(ws.title)
            except ValueError:
                continue
        check(len(candidates) == 1, '工作表缺失或歧义，请指定 --sheet 或 --month-sheet')
        return candidates[0]
    finally:
        book.close()


def raw_rows(path, sheet):
    if path.suffix.lower() == '.csv':
        with path.open(encoding='utf-8-sig', newline='') as f:
            yield from csv.reader(f, strict=True)
        return
    check(path.suffix.lower() in ('.xlsx', '.xlsm'), '仅支持 CSV 或 Excel')
    from openpyxl import load_workbook
    formulas = load_workbook(path, read_only=True)
    cached = load_workbook(path, data_only=True, read_only=True)
    try:
        name = sheet or formulas.sheetnames[0]
        for row, values in zip(formulas[name].rows, cached[name].values, strict=True):
            yield ['#UNCACHED' if c.data_type == 'f' and v is None else v for c, v in zip(row, values, strict=True)]
    finally:
        formulas.close()
        cached.close()


class Table:
    def __init__(self):
        self.headers, self.rows, self.bad, self.ignored = [], [], [], []
        self.current = None
        self.currencies = set()
        self.first_money = None
        self.companion = None

    def read(self, path, site=None, sheet=None, recipe=None, header_row=None, flow=None):
        check(header_row is None or 1 <= header_row <= 1048576, '表头行越界')
        sheet = resolve_sheet(Path(path), sheet, recipe, header_row, flow)
        stream = raw_rows(Path(path), sheet)
        try:
            prefix = list(islice(stream, header_row or 12))
            offset = locate_header(prefix, recipe, header_row, flow)
            head = prefix[offset-1]
            names = [str(x or '').strip().casefold() for x in head]
            if recipe:
                check(len(recipe) in (2, 3) and len({x.strip().casefold() for x in recipe}) == len(recipe), '配方列无效')
                targets = ['ref', 'due', 'paid'] if len(recipe) == 3 else ['ref', 'weight']
                aliases = {x.strip().casefold(): y for x, y in zip(recipe, targets)}
                self.headers = []
                for x in names:
                    if x in aliases:
                        self.headers.append(aliases[x])
                    else:
                        mapped = NAMES.get(x.replace(' ', '_'))
                        self.headers.append(mapped if mapped in ('currency', 'site', 'store') else '_')
            else:
                self.headers = [NAMES.get(x.replace(' ', '_'), '_') for x in names]
            known = [x for x in self.headers if x != '_']
            check(len(set(known)) == len(known) and len(set(filter(None, names))) == sum(map(bool, names)),
                  '重复表头或同义列')
            check(known and all(classify_cell(x) == 'ok' for x in names), '空表头、错误值或未缓存公式')
            if recipe:
                check(set(targets) <= set(known), '指定列不完整')
            for line in chain(prefix[offset:], stream):
                self.current = [x.strip() if isinstance(x, str) else x for x in line]
                if not any(v not in (None, '') for v in self.current):
                    continue
                check(len(line) == len(names), '缺行或列数不符')
                row = {h: v for h, v in zip(self.headers, self.current) if h != '_'}
                primary = next((c for c in ('ref','asin','sku','msku') if c in row), None)
                key = row.get(primary)
                if primary and (str(key).casefold() in FOOTER_TOKENS or
                                key in MISSING and str(row.get('store')).casefold() in FOOTER_TOKENS):
                    self.ignored.append(row)
                    continue
                for field in ('store', 'site'):
                    check(field not in row or classify_cell(row[field]) == 'ok', '店铺或站点空白或错误')
                if 'site' in row and row['site'] not in MISSING:
                    raw_s = str(row['site']).strip()
                    norm_s = SITE_NAMES.get(raw_s.upper(), SITE_NAMES.get(raw_s))
                    check(norm_s in SITES, '站点不符')
                    row['site'] = norm_s
                    if site and row['site'] != site:
                        row['_site_mismatch'] = True
                else:
                    inferred = infer_store_site(row.get('store'))
                    if inferred:
                        row['site'] = inferred
                        if site and inferred != site:
                            row['_site_mismatch'] = True
                    elif site:
                        row['site'] = site
                self.rows.append(row)
            check(self.rows, '空表')
            return self.rows
        finally:
            stream.close()

    def _check_row_currency(self, row):
        if 'currency' in row and row['currency'] not in MISSING:
            code = normalize_currency(row['currency'])
            check(code, '币种未识别')
            self.currencies.add(code)
            check(len(self.currencies) <= 1, '混合币种')

    def money(self, row, field):
        self.current = row
        self._check_row_currency(row)
        n = number(row.get(field), 'money', self.currencies)
        if self.first_money is None and self.currencies:
            self.first_money = row
        return n

    def safe_money(self, row, field):
        self.current = row
        self._check_row_currency(row)
        n, err = safe_number(row.get(field), 'money', self.currencies)
        if self.first_money is None and self.currencies:
            self.first_money = row
        return n, err

    def warn(self, *rows):
        for r in rows:
            if len(self.bad) < 5 and r not in self.bad:
                self.bad.append(r)

    def sample(self, failed, tokens=None):
        # Keep structure, locale and equality, never unknown columns or identifiers.
        selected = []
        control = next((r for r in self.rows if r not in self.bad and r != self.current), None)
        for r in [self.current if failed else None, self.first_money, *self.bad, control, self.current, *self.rows[:2]]:
            if r is not None and r not in selected and len(selected) < 6:
                selected.append(r)
        tokens = {} if tokens is None else tokens

        def clean(h, v):
            if classify_cell(v) == 'excel_error_value':
                return '#N/A'
            if v in MISSING:
                return v
            s = str(v)
            if h not in NUMERIC | {'site','currency','label','seasonal','stage'}:
                key_val = s.strip().upper() if h in ('asin','ref') else s.strip()
                field_tokens = tokens.setdefault(h, {})
                return field_tokens.setdefault(key_val, f'K{len(field_tokens)+1}')
            if h not in NUMERIC:
                return s if s in (*SITES, *CODES, '是', '否', '新品', '节日', '铺货-B4') else 'OTHER'
            if re.fullmatch(r'[0-9.,%£€¥$ -]{1,32}', s) and len(re.sub(r'\D', '', s)) < 9:
                return s
            return 'INVALID'

        rows = [[clean(h, r.get(h) if isinstance(r, dict) else r[i] if i < len(r) else None)
                 for i, h in enumerate(self.headers) if h != '_'] for r in selected]
        sample = dict(headers=[h if h in ALIASES or h in ('due','paid') else 'ref' for h in self.headers if h != '_'], rows=rows)
        if self.companion is not None:
            sample['month'] = self.companion.sample(failed, tokens)
        return sample
