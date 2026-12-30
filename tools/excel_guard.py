#!/usr/bin/env python3
"""Deterministic Excel guard: field locking, formula protection, and cell-level diff."""

import argparse
import json
import sys
from pathlib import Path
from openpyxl import load_workbook


def parse_lock_cells(lock_arg: str) -> set[str]:
    if not lock_arg:
        return set()
    return {c.strip().upper() for c in lock_arg.split(",") if c.strip()}


def is_formula(val) -> bool:
    return isinstance(val, str) and val.startswith("=")


def cmd_diff(args):
    wb_old = load_workbook(args.old, data_only=False)
    wb_new = load_workbook(args.new, data_only=False)
    sheet_name = args.sheet or wb_old.sheetnames[0]
    if sheet_name not in wb_old.sheetnames or sheet_name not in wb_new.sheetnames:
        print(json.dumps({"error": f"Sheet '{sheet_name}' not found in both workbooks"}, ensure_ascii=False))
        sys.exit(1)

    ws_old = wb_old[sheet_name]
    ws_new = wb_new[sheet_name]
    max_r = max(ws_old.max_row, ws_new.max_row)
    max_c = max(ws_old.max_column, ws_new.max_column)

    changes = []
    formula_altered = []
    for r in range(1, max_r + 1):
        for c in range(1, max_c + 1):
            c_old = ws_old.cell(r, c)
            c_new = ws_new.cell(r, c)
            if c_old.value != c_new.value:
                coord = c_old.coordinate
                item = {
                    "cell": coord,
                    "old": c_old.value,
                    "new": c_new.value,
                    "old_len": len(str(c_old.value)) if c_old.value is not None else 0,
                    "new_len": len(str(c_new.value)) if c_new.value is not None else 0,
                }
                changes.append(item)
                if is_formula(c_old.value) and not is_formula(c_new.value):
                    formula_altered.append(coord)

    result = {
        "sheet": sheet_name,
        "changed_count": len(changes),
        "formula_overwritten": formula_altered,
        "changes": changes,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_patch(args):
    src = Path(args.input)
    dst = Path(args.output)
    if src.resolve() == dst.resolve():
        print(json.dumps({"error": "Refusing to overwrite source workbook in place. Use a new --output path."}, ensure_ascii=False))
        sys.exit(2)

    updates_path = Path(args.updates)
    if updates_path.exists():
        updates = json.loads(updates_path.read_text(encoding="utf-8"))
    else:
        updates = json.loads(args.updates)

    locked = parse_lock_cells(args.lock)
    wb = load_workbook(src, data_only=False)
    sheet_name = args.sheet or wb.sheetnames[0]
    ws = wb[sheet_name]

    violations = []
    before_vals = {}
    for coord_raw, new_val in updates.items():
        coord = coord_raw.strip().upper()
        cur_val = ws[coord].value
        before_vals[coord] = cur_val
        if coord in locked:
            violations.append({"cell": coord, "reason": "locked_human_field"})
        elif is_formula(cur_val) and not args.allow_formula:
            violations.append({"cell": coord, "reason": "formula_protected", "formula": cur_val})

    if violations:
        print(json.dumps({"status": "blocked", "violations": violations}, ensure_ascii=False, indent=2))
        sys.exit(3)

    for coord_raw, new_val in updates.items():
        coord = coord_raw.strip().upper()
        ws[coord].value = new_val

    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dst)

    # Re-read saved file to verify exact persisted values
    wb_verify = load_workbook(dst, data_only=False)
    ws_verify = wb_verify[sheet_name]
    applied = []
    for coord_raw in updates:
        coord = coord_raw.strip().upper()
        applied.append({
            "cell": coord,
            "before": before_vals[coord],
            "after": ws_verify[coord].value,
            "after_len": len(str(ws_verify[coord].value)) if ws_verify[coord].value is not None else 0,
        })

    print(json.dumps({
        "status": "ok",
        "output": str(dst),
        "sheet": sheet_name,
        "locked_verified_untouched": sorted(locked),
        "applied_changes": applied,
    }, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Safe Excel patching with human-field lock and cell diff.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_diff = sub.add_parser("diff", help="Diff two workbooks cell by cell")
    p_diff.add_argument("--old", required=True)
    p_diff.add_argument("--new", required=True)
    p_diff.add_argument("--sheet", default=None)
    p_diff.set_defaults(func=cmd_diff)

    p_patch = sub.add_parser("patch", help="Safely patch specific cells without touching locked/formula cells")
    p_patch.add_argument("--input", required=True)
    p_patch.add_argument("--output", required=True)
    p_patch.add_argument("--updates", required=True, help="JSON string or path to JSON dict of {cell: value}")
    p_patch.add_argument("--lock", default="", help="Comma-separated locked cells, e.g. U3,V3")
    p_patch.add_argument("--sheet", default=None)
    p_patch.add_argument("--allow-formula", action="store_true")
    p_patch.set_defaults(func=cmd_patch)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
