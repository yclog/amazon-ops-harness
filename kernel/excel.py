"""Only publish a new, verified XLSX. Never touch either input to verify()."""
import re
from io import BytesIO
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string
from kernel.journal import check


def coordinate(w, ref, sheet=None):
    name, sep, cell = ref.strip().rpartition('!')
    name = name.strip().strip("'").replace("''", "'") if sep else (sheet or w.sheetnames[0])
    names = {s.casefold(): s for s in w.sheetnames}
    m = re.fullmatch(r'\$?([A-Za-z]{1,3})\$?([0-9]+)', cell.strip())
    check(m and name.casefold() in names, '无效的表名或坐标')
    col, row = column_index_from_string(m[1]), int(m[2])
    check(col <= 16384 and 1 <= row <= 1048576, '坐标越界')
    return names[name.casefold()], row, col


def verify(src, dst, allowed, locked):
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
    check(src.suffix.lower() == '.xlsx' and type(updates) is dict and updates, '仅支持非空 xlsx 局部修改')
    original = src.read_bytes()
    w = load_workbook(BytesIO(original))
    target_sheet = coordinate(w, 'A1', sheet)[0] if sheet else None
    locked = set()
    for ref in locks:
        if '!' in ref:
            locked.add(coordinate(w, ref))
        else:
            locked.update(coordinate(w, ref, sname) for sname in w.sheetnames)
    allowed = set()
    for ref, value in updates.items():
        pos = coordinate(w, ref, target_sheet)
        check(not target_sheet or pos[0] == target_sheet, '禁止跨表修改未授权工作表')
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


def report(rows):
    """Build a plain draft sheet. No input string is executed as a formula."""
    from openpyxl import Workbook
    w = Workbook()
    s = w.active
    s.title = '待人工审批'
    columns = list(dict.fromkeys(k for r in rows for k in r))
    check(columns, '无可交付行')
    s.append(columns)
    for r in rows:
        s.append([str(r[k]) if isinstance(r.get(k), (dict,list)) else r.get(k) for k in columns])
        for cell in s[s.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = 's'
    s.freeze_panes = 'A2'
    s.auto_filter.ref = s.dimensions
    out = BytesIO()
    w.save(out)
    return out.getvalue()
