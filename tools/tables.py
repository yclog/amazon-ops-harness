"""One strict reader for all exports. Preserve positional headers until ambiguity checks pass."""
import csv
import math
import re
from decimal import Decimal
from pathlib import Path
from openpyxl import load_workbook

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
    'sku': 'sku',
    'msku': 'msku',
    'ref': '单号 货件号 ref',
    'weight': 'chargeable_kg 计费重 计费重量 重量 实重 毛重 weight weight_kg cbm volume 体积 材积',
    'basis_value': 'value declared_value 货值 申报价值 申报金额 分摊基数 basis',
}
NAMES = {word: key for key, words in ALIASES.items() for word in [key, *words.split()]}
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
        if mode == 'money' and isinstance(value, str):
            check(not re.fullmatch(r'0,\d{3}', s.strip('€£¥￥$ ')), '小数位数不明')
        if mode == 'money':
            for token, code in CODE_TOKENS:
                if s.startswith(token) or s.endswith(token):
                    if currencies is not None:
                        currencies.add(code)
                    s = (s.removeprefix(token) if s.startswith(token) else s.removesuffix(token)).strip()
                    break
            if currencies is not None:
                check(len(currencies) <= 1, '混合币种')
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
    if value in MISSING:
        return None, None
    if isinstance(value, str) and value.strip().upper() in ERROR_TOKENS:
        return None, 'excel_error_value'
    try:
        return number(value, mode, currencies), None
    except ValueError as exc:
        if '币种' in str(exc):
            raise
        return None, 'invalid_number'


def raw_rows(path, sheet):
    if path.suffix.lower() == '.csv':
        with path.open(encoding='utf-8-sig', newline='') as f:
            yield from csv.reader(f, strict=True)
        return
    check(path.suffix.lower() in ('.xlsx', '.xlsm'), '仅支持 CSV 或 Excel')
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

    def read(self, path, site=None, sheet=None, recipe=None):
        stream = raw_rows(Path(path), sheet)
        try:
            head = next(stream, [])
            names = [str(x or '').strip().casefold() for x in head]
            if recipe:
                check(len(recipe) in (2, 3), '配方列数无效')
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
            check(bool(names) and all(names) and '#uncached' not in names, '空表头或未缓存公式')
            for line in stream:
                self.current = [x.strip() if isinstance(x, str) else x for x in line]
                if not any(v not in (None, '') for v in self.current):
                    continue
                check(len(line) == len(names), '缺行或列数不符')
                row = {h: v for h, v in zip(self.headers, self.current) if h != '_'}
                key_cols = [c for c in ('asin', 'store', 'site', 'ref', 'sku', 'msku') if c in row]
                if not key_cols:
                    key_cols = [c for c in ('term', 'keyword') if c in row]
                if any(str(row.get(c) or '').strip().casefold() in FOOTER_TOKENS for c in key_cols):
                    self.ignored.append(row)
                    continue
                if not recipe:
                    for field in ('store', 'site'):
                        check(field not in row or row[field] not in MISSING, '店铺或站点空白')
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
                    elif site and not recipe:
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
        for r in [self.current if failed else None, self.first_money, *self.bad, control]:
            if r is not None and r not in selected and len(selected) < 6:
                selected.append(r)
        tokens = {} if tokens is None else tokens

        def clean(h, v):
            if v in MISSING:
                return v
            s = str(v)
            if h in ('store', 'asin', 'term', 'keyword', 'ref', 'sku', 'msku', 'product_name', 'title'):
                key_val = s.strip().upper() if h == 'asin' else s.strip()
                return tokens.setdefault((h, key_val), f'K{len(tokens)+1}')
            if h in ('site', 'currency', 'label', 'seasonal'):
                return s if s in (*SITES, *CODES, '是', '否', '新品', '节日', '铺货-B4') else 'OTHER'
            if re.fullmatch(r'[0-9.,%£€¥$ -]{1,32}', s) and len(re.sub(r'\D', '', s)) < 9:
                return s
            return 'INVALID'

        rows = [[clean(h, r.get(h) if isinstance(r, dict) else r[i] if i < len(r) else None)
                 for i, h in enumerate(self.headers) if h != '_'] for r in selected]
        sample = dict(headers=[h for h in self.headers if h != '_'], rows=rows)
        if self.companion is not None:
            sample['month'] = self.companion.sample(failed, tokens)
        return sample
