"""Independent Excel artifact guard enforcing normalized cell locks, allowlists, sheet integrity, and formula protection."""

import re
from pathlib import Path
from typing import Any
from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter


class ArtifactGuardViolation(RuntimeError):
    """Raised when a modified Excel workbook violates lock, allowlist, sheet, or formula invariants."""


def normalize_cell_ref(default_sheet: str, ref: str) -> tuple[str, int, int]:
    """Normalize 'Sheet1!$U$3', '$U$3', 'U03', or 'u3' to canonical (sheet, row, col)."""
    raw = ref.strip()
    if "!" in raw:
        sheet_part, coord_part = raw.split("!", 1)
        sheet_name = sheet_part.strip().strip("'\"")
    else:
        sheet_name = default_sheet
        coord_part = raw

    coord = coord_part.strip().replace("$", "").upper()
    m = re.match(r"^([A-Z]+)(\d+)$", coord)
    if not m:
        raise ValueError(f"Invalid Excel cell reference: {ref!r}")
    col_letters, row_digits = m.group(1), m.group(2)
    canonical_coord = f"{col_letters}{int(row_digits)}"
    row_idx, col_idx = coordinate_to_tuple(canonical_coord)
    return (sheet_name, row_idx, col_idx)


def format_canonical(ref_tuple: tuple[str, int, int]) -> str:
    sheet_name, row_idx, col_idx = ref_tuple
    return f"{sheet_name}!{get_column_letter(col_idx)}{row_idx}"


def is_formula(val: Any) -> bool:
    return isinstance(val, str) and val.startswith("=")


def diff_workbooks(src_path: Path, dst_path: Path) -> dict[str, Any]:
    """Pure read-only all-sheet workbook diff (never modifies or deletes files)."""
    wb_old = load_workbook(src_path, data_only=False)
    wb_new = load_workbook(dst_path, data_only=False)

    all_sheets = list(dict.fromkeys(wb_old.sheetnames + wb_new.sheetnames))
    changes = []
    sheet_changes = []
    formula_changes = []
    merged_changes = []

    for sheet_name in all_sheets:
        in_old = sheet_name in wb_old.sheetnames
        in_new = sheet_name in wb_new.sheetnames
        if not in_old or not in_new:
            sc = {
                "sheet": sheet_name,
                "action": "removed" if in_old else "added",
                "old": "present" if in_old else "absent",
                "new": "present" if in_new else "absent",
            }
            sheet_changes.append(sc)
            changes.append({
                "sheet": sheet_name,
                "cell": "__SHEET__",
                "old": sc["old"],
                "new": sc["new"],
            })
            continue
        ws_old = wb_old[sheet_name]
        ws_new = wb_new[sheet_name]

        old_merged = {str(r) for r in ws_old.merged_cells.ranges}
        new_merged = {str(r) for r in ws_new.merged_cells.ranges}
        if old_merged != new_merged:
            merged_changes.append({"sheet": sheet_name, "old": sorted(old_merged), "new": sorted(new_merged)})

        max_r = max(ws_old.max_row, ws_new.max_row)
        max_c = max(ws_old.max_column, ws_new.max_column)
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                v_old = ws_old.cell(r, c).value
                v_new = ws_new.cell(r, c).value
                if v_old != v_new:
                    coord = f"{get_column_letter(c)}{r}"
                    item = {
                        "sheet": sheet_name,
                        "cell": coord,
                        "canonical": (sheet_name, r, c),
                        "old": v_old,
                        "new": v_new,
                        "old_len": len(str(v_old)) if v_old is not None else 0,
                        "new_len": len(str(v_new)) if v_new is not None else 0,
                    }
                    changes.append(item)
                    if is_formula(v_old):
                        formula_changes.append(format_canonical((sheet_name, r, c)))

    return {
        "sheets_checked": all_sheets,
        "changed_count": len(changes),
        "sheet_changes": sheet_changes,
        "formula_changed": formula_changes,
        "merged_range_changes": merged_changes,
        "changes": [
            {k: v for k, v in ch.items() if k != "canonical"}
            for ch in changes
        ],
        "_canonical_changes": [ch["canonical"] for ch in changes if "canonical" in ch],
    }


def verify_excel_modification(
    src_path: Path,
    dst_path: Path,
    allowed_refs: list[str],
    locked_refs: list[str],
    default_sheet: str | None = None,
    allow_formula_change: bool = False,
) -> dict[str, Any]:
    """Post-patch verification guard for AI-generated outputs ONLY (deletes dst on violation; never call on human-edited files)."""
    wb_src = load_workbook(src_path, data_only=False)
    sheet_0 = default_sheet or wb_src.sheetnames[0]

    allowed_set = {normalize_cell_ref(sheet_0, r) for r in allowed_refs if r.strip()}
    locked_set = {normalize_cell_ref(sheet_0, r) for r in locked_refs if r.strip()}
    locked_sheets = {t[0] for t in locked_set}

    diff = diff_workbooks(src_path, dst_path)
    actual_set = set(diff["_canonical_changes"])

    violations = []

    # P0-07: Any unauthorized sheet addition or deletion is a hard violation (prevents whole-sheet lock bypass!)
    if diff["sheet_changes"]:
        removed_locked_sheets = [
            sc["sheet"] for sc in diff["sheet_changes"]
            if sc["action"] == "removed" and sc["sheet"] in locked_sheets
        ]
        if removed_locked_sheets:
            violations.append({"type": "locked_sheet_removed", "sheets": removed_locked_sheets})
        violations.append({"type": "unauthorized_sheet_change", "details": diff["sheet_changes"]})

    locked_touched = sorted(format_canonical(t) for t in (actual_set & locked_set))
    if locked_touched:
        violations.append({"type": "locked_human_field_modified", "cells": locked_touched})

    unauthorized = sorted(format_canonical(t) for t in (actual_set - allowed_set))
    if unauthorized:
        violations.append({"type": "change_outside_allowlist", "cells": unauthorized})

    if diff["formula_changed"] and not allow_formula_change:
        violations.append({"type": "formula_modified", "cells": diff["formula_changed"]})

    if diff["merged_range_changes"]:
        violations.append({"type": "merged_cells_changed", "details": diff["merged_range_changes"]})

    if violations:
        if dst_path.resolve() != src_path.resolve() and dst_path.exists():
            dst_path.unlink()
        raise ArtifactGuardViolation(f"Excel guard blocked modification: {violations}")

    diff.pop("_canonical_changes", None)
    diff["locked_verified_untouched"] = sorted(format_canonical(t) for t in locked_set)
    return diff
