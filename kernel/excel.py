"""Only publish a new, verified XLSX. Never touch either input to verify()."""
import re
from io import BytesIO
from itertools import chain
from kernel.journal import check


def coordinate(w, ref, sheet=None):
    from openpyxl.utils import column_index_from_string
    name, sep, cell = ref.strip().rpartition('!')
    name = name.strip().strip("'").replace("''", "'") if sep else (sheet or w.sheetnames[0])
    names = {s.casefold(): s for s in w.sheetnames}
    m = re.fullmatch(r'\$?([A-Za-z]{1,3})\$?([0-9]+)', cell.strip())
    check(m and name.casefold() in names, '无效的表名或坐标')
    col, row = column_index_from_string(m[1]), int(m[2])
    check(col <= 16384 and 1 <= row <= 1048576, '坐标越界')
    return names[name.casefold()], row, col


def verify(src, dst, allowed, locked):
    from openpyxl import load_workbook
    old, new = load_workbook(src), load_workbook(dst)
    check(old.sheetnames == new.sheetnames, '禁止增删、移动或重命名工作表')
    changes = []
    for a, b in zip(old, new):
        check(set(map(str, a.merged_cells)) == set(map(str, b.merged_cells)), '合并区域有变化')
        for i, k in a._cells.keys() | b._cells.keys():
            x, y = a.cell(i, k), b.cell(i, k)
            if x.value == y.value and (x.data_type == y.data_type or x.value is None):
                continue
            pos = a.title, i, k
            check(pos in allowed and pos not in locked and 'f' not in (x.data_type, y.data_type),
                  '锁格、公式或范围外变动')
            changes.append(f'{a.title}!{x.coordinate}')
    return changes


def patch(src, updates, locks, sheet=None):
    from openpyxl import load_workbook
    check(src.suffix.lower() == '.xlsx' and type(updates) is dict and updates, '仅支持非空 xlsx 局部修改')
    original = src.read_bytes()
    w = load_workbook(BytesIO(original))
    target_sheet = coordinate(w, 'A1', sheet)[0]
    locked = set()
    for ref in locks:
        if '!' in ref:
            locked.add(coordinate(w, ref))
        else:
            locked.update(coordinate(w, ref, sname) for sname in w.sheetnames)
    allowed = set()
    for ref, value in updates.items():
        pos = coordinate(w, ref, target_sheet)
        check(pos[0] == target_sheet, '禁止跨表修改未授权工作表')
        check(pos not in locked and pos not in allowed, '锁格或重复坐标')
        cell = w[pos[0]].cell(*pos[1:])
        check(cell.data_type != 'f', '禁止改公式')
        cell.value = value
        check(cell.data_type != 'f' and cell.value == value, '禁止写公式或截断文本')
        allowed.add(pos)
    out = BytesIO()
    w.save(out)
    changes = verify(BytesIO(original), out, allowed, locked)
    return out.getvalue(), changes


REASONS = {'site_mismatch': '站点不符', 'invalid_key': '主键错误', 'invalid_term': '搜索词错误',
           'invalid_orig_label': '原标签错误', 'sales_spike': '周销暴涨', 'seasonal(G25)': '季节品需核对截止日',
           'blank_orig_label(G16)': '缺原标签', 'above_acos_limit': '广告费率超线',
           'unconfirmed_acos_limit(G21)': '安全线未确认', 'conflicting_inventory_snapshots': '库存冲突',
           'zero_sales_zero_margin(G18)': '周销和周毛利双零，核对月毛利',
           'missing_or_zero_30d_margin(G18)': '月毛利缺失或为零', 'zero_7d_margin(G18)': '周毛利为零',
           'zero_sales_positive_7d_margin(G18)': '周销为零但周毛利为正', 'invalid_amount': '金额缺失或错误',
           'price_limit': '报价达到采购门槛', 'missing_or_zero_quote': '缺少正数报价，待询价',
           'difference': '实付与应付不符', 'zero_clicks': '无点击', 'spend_without_sales': '有花费无销售',
           'invalid_or_uncached_metric': '指标缺失或公式无缓存', 'invalid_number': '数字格式或精度待核',
           'excel_error_value': '原表含错误值', 'uncached_excel_formula': '公式无缓存',
           'zero_orders': '无订单', 'missing_or_nonpositive_weight': '基数缺失或非正数'}


def report(rows, campaigns=None):
    from openpyxl import Workbook
    w = Workbook()
    w.active.title = '待人工审批'

    def write(sheet, data):
        columns = list(dict.fromkeys(k for r in data for k in r))
        check(columns, '无可交付行')
        for row in chain([columns], ([r.get(k) for k in columns] for r in data)):
            sheet.append([str(v) if isinstance(v, (dict, list)) else v for v in row])
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            sheet.column_dimensions[cell.column_letter].width = 24

    data = []
    for r in rows:
        reasons = r.get('gate_reasons') or r.get('alerts') or []
        if r.get('stage_status') in ('unconfirmed_assumed_mature','unconfirmed'):
            reasons = [*reasons,'阶段未确认，禁止直接投放']
        pending = reasons or r.get('needs_review') or r.get('provisional') or r.get('eligible') is False
        status = '排除' if r.get('bucket') == 'excluded_terms' else '待核' if pending else '草案'
        reason = '、'.join(REASONS.get(x, '请核对（'+x+'）') for x in reasons)
        data.append(dict(r, 状态=status, 原因=reason or ('有基数排除，暂算' if r.get('provisional') else ''),
                         建议='暂停采用，核实原表' if status != '草案' else '人工复核后决定'))
    write(w.active, data)
    if campaigns is not None:
        draft = w.create_sheet('活动草案（只读）')
        write(draft, campaigns or [{'状态': '无候选活动'}])
        draft.protection.sheet = True
    out = BytesIO()
    w.save(out)
    return out.getvalue()
