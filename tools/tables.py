"""One strict reader for all exports. Preserve positional headers until ambiguity checks pass."""
import csv
import re
from decimal import Decimal
from pathlib import Path
from openpyxl import load_workbook

from kernel.journal import SITES, check

ALIASES = {
    'store': '店铺', 'site': '站点 国家', 'asin': 'asin', 'price': '报价 采购价',
    'weekly_sales': '周销 周销量 近7天销量 7天销量 销量 sales_7d', 'prev': '前周销量 上周销量 前7天销量 prev_weekly_sales',
    'available': '可用 可用库存 总可用', 'transfer': '待调仓 调仓中 pending_transfer',
    'fba': 'fba可售 fba_sellable', 'fbm': 'fbm可售 fbm_sellable', 'reserved': '预留 fba预留',
    'inbound': '入库中 fba入库中 在途', 'seasonal': '季节品 is_seasonal',
    'label': '原标签 listing标签 标签 标签1 orig_label tag',
    'margin': '近7天利润 毛利率 7天毛利率 margin_7d', 'month': '30天毛利率 近30天利润 margin_30d',
    'term': '客户搜索词 用户搜索词 买家搜索词 搜索词 customer_search_term search_term',
    'keyword': '关键词', 'clicks': '点击 点击量', 'spend': '花费 广告花费 支出',
    'ad_sales': '广告销售额 7天广告销售额', 'sales': '销售额', 'orders': '订单 订单量',
    'ad_orders': '广告订单 广告订单量 7天广告订单', 'currency': '币种 货币',
}
NAMES = {word: key for key, words in ALIASES.items() for word in [key, *words.split()]}
MISSING = (None, '', '-', '--', '#UNCACHED')
CODES = {'€': 'EUR', '£': 'GBP', '¥': 'CNY', '￥': 'CNY', 'EUR': 'EUR', 'GBP': 'GBP', 'CNY': 'CNY'}


def number(value, mode='count', currencies=None):
    if value in MISSING:
        return None
    s = str(value).strip().upper()
    if mode == 'money' and isinstance(value, str):
        check(not re.fullmatch(r'0,\d{3}', s.strip('€£¥￥ ')), '小数位数不明')
    if mode == 'money':
        for token, code in CODES.items():
            if s.startswith(token) or s.endswith(token):
                currencies.add(code)
                s = (s.removeprefix(token) if s.startswith(token) else s.removesuffix(token)).strip()
                break
        check(len(currencies) <= 1, '混合币种')
    pct = mode == 'ratio' and s.endswith('%')
    if pct:
        s = s[:-1]
    if re.fullmatch(r'-?\d{1,3}(,\d{3})+(\.\d+)?', s) and mode != 'ratio':
        s = s.replace(',', '')
    elif re.fullmatch(r'-?\d{1,3}(\.\d{3})+,\d+', s):
        s = s.replace('.', '').replace(',', '.')
    else:
        s = s.replace(',', '.')
    check(re.fullmatch(r'-?\d+(\.\d+)?', s) and len(s) <= 20, '数字格式错误')
    n = Decimal(s)
    if mode == 'ratio':
        n = n/100 if pct else n
        check(n <= 1, '毛利率缺百分号或超过 100%')
        return n
    check(n >= 0, '负数需复核')
    if mode == 'money':
        check(n == n.quantize(Decimal('.01')), '金额精度异常')
        return n
    check(n == int(n), '数量必须是整数')
    return int(n)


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
        self.headers, self.rows, self.bad = [], [], []
        self.current = None
        self.currencies = set()
        self.first_money = None
        self.companion = None

    def read(self, path, site=None, sheet=None, recipe=None):
        stream = raw_rows(Path(path), sheet)
        try:
            head = next(stream, [])
            names = [str(x or '').strip().casefold() for x in head]
            aliases = NAMES if not recipe else {x.strip().casefold(): y for x, y in zip(recipe, ['ref','due','paid'])}
            self.headers = [aliases.get(x.replace(' ', '_') if not recipe else x, '_') for x in names]
            known = [x for x in self.headers if x != '_']
            check(len(set(known)) == len(known) and len(set(filter(None, names))) == sum(map(bool, names)),
                  '重复表头或同义列')
            check(bool(names) and all(names) and '#uncached' not in names, '空表头或未缓存公式')
            for line in stream:
                self.current = [x.strip() if isinstance(x, str) else x for x in line]
                check(len(line) == len(names), '缺行或列数不符')
                row = {h: v for h, v in zip(self.headers, self.current) if h != '_'}
                if not recipe:
                    for field in ('store', 'site'):
                        check(field not in row or row[field] not in MISSING, '店铺或站点空白')
                    if 'site' in row:
                        row['site'] = str(row['site']).upper()
                        check(row['site'] in SITES and (not site or row['site'] == site), '站点不符')
                    elif site:
                        row['site'] = site
                self.rows.append(row)
            check(self.rows, '空表')
            return self.rows
        finally:
            stream.close()

    def money(self, row, field):
        self.current = row
        if 'currency' in row:
            code = CODES.get(str(row['currency']).upper())
            check(code, '币种未识别')
            self.currencies.add(code)
        n = number(row.get(field), 'money', self.currencies)
        if self.first_money is None and self.currencies:
            self.first_money = row
        return n

    def warn(self, *rows):
        for r in rows:
            if len(self.bad) < 5 and r not in self.bad:
                self.bad.append(r)

    def sample(self, failed):
        # Keep structure, locale and equality, never unknown columns or identifiers.
        selected = []
        control = next((r for r in self.rows if r not in self.bad and r != self.current), None)
        for r in [self.current if failed else None, self.first_money, *self.bad, control]:
            if r is not None and r not in selected and len(selected) < 6:
                selected.append(r)
        tokens = {}

        def clean(h, v):
            if v in MISSING:
                return v
            s = str(v)
            if h in ('store', 'asin', 'term', 'keyword', 'ref'):
                return tokens.setdefault((h, s), f'K{len(tokens)+1}')
            if h in ('site', 'currency', 'label', 'seasonal'):
                return s if s in (*SITES, *CODES, '是', '否', '新品', '节日', '铺货-B4') else 'OTHER'
            if re.fullmatch(r'[0-9.,%£€¥ -]{1,22}', s) and len(re.sub(r'\D', '', s)) < 9:
                return s
            return 'INVALID'

        rows = [[clean(h, r.get(h) if isinstance(r, dict) else r[i] if i < len(r) else None)
                 for i, h in enumerate(self.headers) if h != '_'] for r in selected]
        sample = dict(headers=[h for h in self.headers if h != '_'], rows=rows)
        if self.companion is not None:
            sample['month'] = self.companion.sample(failed)
        return sample
