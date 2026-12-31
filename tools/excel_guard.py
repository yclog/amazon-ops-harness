#!/usr/bin/env python3
"""Safe Excel tool backed by kernel.artifact_guard: snapshot, patch, and all-sheet diff."""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from openpyxl import load_workbook

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.artifact_guard import (
    ArtifactGuardViolation,
    diff_workbooks,
    format_canonical,
    is_formula,
    normalize_cell_ref,
    verify_excel_modification,
)
from kernel.release_gate import verify_protected_intact
from kernel.tool_runtime import begin_run, finish_run, register_artifact


def _boot_check(skip: bool) -> None:
    if skip:
        return
    ok, issues = verify_protected_intact()
    if not ok:
        print(json.dumps({"error": "protected_kernel_tampered", "issues": issues}, ensure_ascii=False))
        sys.exit(1)


def _parse_refs(arg: str) -> list[str]:
    if not arg:
        return []
    return [c.strip() for c in arg.split(",") if c.strip()]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_snapshot(args):
    src = Path(args.input)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_path = out_dir / f"{src.stem}.snapshot{src.suffix}"
    shutil.copy2(src, snap_path)
    meta = {
        "source": str(src),
        "snapshot": str(snap_path),
        "sha256": _sha256(src),
    }
    meta_path = out_dir / f"{src.stem}.snapshot.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": "ok", **meta}, ensure_ascii=False, indent=2))


def cmd_diff(args):
    src = Path(args.old)
    dst = Path(args.new)
    res = diff_workbooks(src, dst)
    res.pop("_canonical_changes", None)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_patch(args):
    src = Path(args.input)
    dst = Path(args.output)
    if src.resolve() == dst.resolve():
        print(json.dumps({"error": "Refusing to overwrite source workbook in place. Use a new --output path."}, ensure_ascii=False))
        sys.exit(2)

    updates_path = Path(args.updates)
    updates = json.loads(updates_path.read_text(encoding="utf-8")) if updates_path.exists() else json.loads(args.updates)

    wb = load_workbook(src, data_only=False)
    default_sheet = args.sheet or wb.sheetnames[0]
    if default_sheet not in wb.sheetnames:
        print(json.dumps({"error": f"Sheet {default_sheet!r} not found"}, ensure_ascii=False))
        sys.exit(2)

    locked_refs = _parse_refs(args.lock)
    locked_canon = {normalize_cell_ref(default_sheet, r) for r in locked_refs}

    # Pre-validate normalized target coordinates against locks and formulas BEFORE touching disk
    allowed_canon: list[tuple[str, int, int]] = []
    violations = []
    for raw_ref, new_val in updates.items():
        canon = normalize_cell_ref(default_sheet, raw_ref)
        sheet_name, row_idx, col_idx = canon
        if sheet_name not in wb.sheetnames:
            violations.append({"cell": format_canonical(canon), "reason": "sheet_not_found"})
            continue
        cur_val = wb[sheet_name].cell(row_idx, col_idx).value
        if canon in locked_canon:
            violations.append({"cell": format_canonical(canon), "reason": "locked_human_field"})
        elif is_formula(cur_val) and not args.allow_formula:
            violations.append({"cell": format_canonical(canon), "reason": "formula_protected", "formula": cur_val})
        else:
            allowed_canon.append(canon)

    if violations:
        print(json.dumps({"status": "blocked", "violations": violations}, ensure_ascii=False, indent=2))
        sys.exit(3)

    for raw_ref, new_val in updates.items():
        sheet_name, row_idx, col_idx = normalize_cell_ref(default_sheet, raw_ref)
        wb[sheet_name].cell(row_idx, col_idx).value = new_val

    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dst)

    rt_root = Path(args.runtime_root).resolve() if getattr(args, "runtime_root", None) else None
    run_info = None
    if not getattr(args, "no_runtime", False):
        run_info = begin_run(rt_root, workflow_id=args.workflow_id, tool_name="excel_guard.py", task_id=args.task_id, input_path=src)

    # Independent post-save verification across ALL sheets (deletes dst if violated!)
    try:
        allowed_strs = [format_canonical(c) for c in allowed_canon]
        verify_res = verify_excel_modification(
            src_path=src,
            dst_path=dst,
            allowed_refs=allowed_strs,
            locked_refs=locked_refs,
            default_sheet=default_sheet,
            allow_formula_change=args.allow_formula,
        )
    except ArtifactGuardViolation as exc:
        if run_info:
            finish_run(rt_root, run_id=run_info["run_id"], status="error", exit_code=3, error_message=str(exc))
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(3)

    art_info = None
    if run_info:
        art_info = register_artifact(
            rt_root,
            task_id=run_info["task_id"],
            run_id=run_info["run_id"],
            workflow_id=args.workflow_id,
            output_path=dst,
            metadata={"locked_refs": locked_refs, "allowed_refs": allowed_strs},
        )
        finish_run(
            rt_root,
            run_id=run_info["run_id"],
            status="ok",
            exit_code=0,
            input_count=len(updates),
            ok_count=verify_res["changed_count"],
            artifact_id=art_info["artifact_id"],
        )

    out_payload = {
        "status": "ok",
        "output": str(dst),
        "locked_verified_untouched": verify_res["locked_verified_untouched"],
        "sheets_checked": verify_res["sheets_checked"],
        "changed_count": verify_res["changed_count"],
        "changes": verify_res["changes"],
    }
    if art_info:
        out_payload["artifact_id"] = art_info["artifact_id"]
        out_payload["task_id"] = run_info["task_id"]
    print(json.dumps(out_payload, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Safe Excel patching with normalized locks, snapshot, and all-sheet diff.")
    parser.add_argument("--no-boot-check", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", help="Save an immutable snapshot copy and SHA-256 metadata")
    p_snap.add_argument("--input", required=True)
    p_snap.add_argument("--output-dir", required=True)
    p_snap.set_defaults(func=cmd_snapshot)

    p_diff = sub.add_parser("diff", help="Diff two workbooks across all sheets")
    p_diff.add_argument("--old", required=True)
    p_diff.add_argument("--new", required=True)
    p_diff.set_defaults(func=cmd_diff)

    p_patch = sub.add_parser("patch", help="Safely patch specific cells with independent post-save guard")
    p_patch.add_argument("--input", required=True)
    p_patch.add_argument("--output", required=True)
    p_patch.add_argument("--updates", required=True, help="JSON string or path to JSON dict of {cell: value}")
    p_patch.add_argument("--lock", default="", help="Comma-separated locked cells, e.g. U3,V3 or Sheet1!$U$3")
    p_patch.add_argument("--sheet", default=None)
    p_patch.add_argument("--allow-formula", action="store_true")
    p_patch.add_argument("--workflow-id", default="listing")
    p_patch.add_argument("--task-id", default=None)
    p_patch.add_argument("--runtime-root", default=None)
    p_patch.add_argument("--no-runtime", action="store_true")
    p_patch.set_defaults(func=cmd_patch)

    args = parser.parse_args()
    _boot_check(args.no_boot_check)
    args.func(args)


if __name__ == "__main__":
    main()
