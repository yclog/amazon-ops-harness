#!/usr/bin/env python3
"""Hardened restock calculator: no silent zero-fill, order-invariant multi-row conflict checks & runtime capture."""

import argparse
import csv
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collectors.dirty_sample import build_minimal_slice
from kernel.release_gate import verify_protected_intact
from kernel.tool_runtime import begin_run, finish_run

COL_ALIASES = {
    "store": ["store", "店铺"],
    "site": ["site", "站点", "国家"],
    "asin": ["asin", "ASIN"],
    "weekly_sales": ["weekly_sales", "周销", "周销量", "近7天销量", "7天销量", "销量"],
    "prev_weekly_sales": ["prev_weekly_sales", "前周销量", "上周销量", "前7天销量"],
    "available": ["available", "可用", "可用库存", "总可用"],
    "pending_transfer": ["pending_transfer", "待调仓", "调仓中"],
    "fbm_sellable": ["fbm_sellable", "FBM可售", "fbm可售"],
    "fba_sellable": ["fba_sellable", "FBA可售", "fba可售"],
    "reserved": ["reserved", "预留", "FBA预留"],
    "inbound": ["inbound", "入库中", "FBA入库中", "在途"],
    "tag": ["tag", "标签", "Listing标签", "原标签", "标签1"],
    "is_seasonal": ["is_seasonal", "季节品"],
}

INV_COMP_KEYS = ("fbm_sellable", "fba_sellable", "pending_transfer", "reserved", "inbound")
SEASONAL_KEYWORDS = ("节日", "季节", "圣诞", "万圣", "seasonal", "holiday", "christmas")
TRUE_TOKENS = {"true", "1", "yes", "y", "是", "对"}
FALSE_TOKENS = {"false", "0", "no", "n", "否", "不是", ""}


def to_float_or_none(val) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if s in ("", "-", "--", "None", "null"):
        return None
    s = s.replace(",", "").replace("%", "")
    try:
        return float(s)
    except ValueError:
        return None


def parse_bool_strict(val) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    norm = str(val).strip().lower()
    if norm in TRUE_TOKENS:
        return True
    if norm in FALSE_TOKENS:
        return False
    raise ValueError(f"Ambiguous boolean value for is_seasonal: {val!r}")


def map_headers_strict(headers: list[str]) -> dict[str, int]:
    cleaned = [str(h or "").strip() for h in headers]
    mapping: dict[str, int] = {}
    for key, aliases in COL_ALIASES.items():
        low_aliases = {a.lower() for a in aliases}
        matches = [idx for idx, h in enumerate(cleaned) if h in aliases or h.lower() in low_aliases]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous duplicate column header for {key!r}: indices {matches} ({[cleaned[i] for i in matches]})")
        if len(matches) == 1:
            mapping[key] = matches[0]
    return mapping


def _load_table_raw(path: Path, sheet: str | None = None) -> tuple[list[str], list, list]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = list(csv.reader(f))
            if not reader:
                return [], [], []
            return [str(c or "").strip() for c in reader[0]], reader[1:], reader[1:]
    elif suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb_val = load_workbook(path, data_only=True)
        wb_fml = load_workbook(path, data_only=False)
        sname = sheet or wb_val.sheetnames[0]
        all_val = list(wb_val[sname].iter_rows(values_only=True))
        all_fml = list(wb_fml[sname].iter_rows(values_only=True))
        if not all_val:
            return [], [], []
        return [str(c or "").strip() for c in all_val[0]], all_val[1:], all_fml[1:]
    raise ValueError(f"Unsupported input format: {suffix}")


def load_rows(path: Path, sheet: str | None = None, *, _capture_meta: dict | None = None) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        raw_items = json.loads(path.read_text(encoding="utf-8"))
        seen_keys = set()
        for it in raw_items:
            k = (str(it.get("store", "DEFAULT")).strip(), str(it.get("site", "DEFAULT")).strip().upper(), str(it.get("asin", "")).strip())
            if k in seen_keys:
                raise ValueError(f"Duplicate (store, site, asin) in JSON input {k}; supply pre-aggregated rows or use CSV/XLSX")
            seen_keys.add(k)
        return raw_items

    headers, raw_rows, formula_rows = _load_table_raw(path, sheet=sheet)
    if _capture_meta is not None:
        _capture_meta["headers"] = headers
        _capture_meta["raw_rows"] = raw_rows
    if not headers:
        return []

    col_map = map_headers_strict(headers)
    if "asin" not in col_map:
        raise ValueError(f"Missing ASIN column in headers: {headers}")
    if _capture_meta is not None:
        _capture_meta["key_col_indices"] = [col_map[k] for k in ("store", "site", "asin") if k in col_map]

    # Aggregate deterministically by (store, site, asin) — order-invariant across ALL columns (P0-08 / B12)
    grouped: dict[tuple[str, str, str], dict] = {}
    for row_idx, row in enumerate(raw_rows):
        if not row or col_map["asin"] >= len(row):
            continue
        asin = str(row[col_map["asin"]] or "").strip()
        if not asin:
            continue
        fml_row = formula_rows[row_idx] if row_idx < len(formula_rows) else row

        def get_val(k):
            idx = col_map.get(k)
            return row[idx] if (idx is not None and idx < len(row)) else None

        def get_num_with_formula_check(k) -> tuple[float | None, bool]:
            idx = col_map.get(k)
            if idx is None:
                return None, False
            v = row[idx] if idx < len(row) else None
            fv = fml_row[idx] if idx < len(fml_row) else None
            if v is None and isinstance(fv, str) and fv.startswith("="):
                return None, True
            return to_float_or_none(v), False

        store = str(get_val("store") or "DEFAULT").strip()
        site = str(get_val("site") or "DEFAULT").strip().upper()
        key = (store, site, asin)

        wsales, w_uncached = get_num_with_formula_check("weekly_sales")
        psales, _ = get_num_with_formula_check("prev_weekly_sales")
        avail, a_uncached = get_num_with_formula_check("available")
        transfer, _ = get_num_with_formula_check("pending_transfer")

        tag_str = str(get_val("tag") or "").strip()
        seasonal_col = parse_bool_strict(get_val("is_seasonal")) if "is_seasonal" in col_map else False
        seasonal_flag = seasonal_col or any(k in tag_str.lower() for k in SEASONAL_KEYWORDS)

        comps = {}
        for comp in ("fbm_sellable", "fba_sellable", "reserved", "inbound"):
            if comp in col_map:
                cv, _ = get_num_with_formula_check(comp)
                comps[comp] = cv

        if key not in grouped:
            comp_seen: dict[str, set] = {}
            comp_seen["available"] = {avail}
            if "pending_transfer" in col_map:
                comp_seen["pending_transfer"] = {transfer}
            for comp, cv in comps.items():
                comp_seen[comp] = {cv}
            grouped[key] = {
                "store": store,
                "site": site,
                "asin": asin,
                "weekly_sales": wsales,
                "prev_weekly_sales": psales if "prev_weekly_sales" in col_map else None,
                "available": avail,
                "pending_transfer": transfer,
                "is_seasonal": seasonal_flag,
                "uncached_formula": bool(w_uncached or a_uncached),
                "inventory_conflict": False,
                "_missing_weekly_sales_in_group": ("weekly_sales" in col_map and wsales is None),
                "_comp_seen": comp_seen,
                "_row_indices": [row_idx],
                "_has_prev_col": "prev_weekly_sales" in col_map,
                "_has_avail_col": "available" in col_map,
                **comps,
            }
        else:
            item = grouped[key]
            item["_row_indices"].append(row_idx)
            # P0-08: NEVER ignore missing weekly_sales on a companion row of the same group!
            if "weekly_sales" in col_map and wsales is None:
                item["_missing_weekly_sales_in_group"] = True
            if wsales is not None:
                item["weekly_sales"] = (item["weekly_sales"] or 0.0) + wsales
            if psales is not None:
                item["prev_weekly_sales"] = (item["prev_weekly_sales"] or 0.0) + psales
            # P0-08: Check ALL inventory columns deterministically regardless of row order!
            item["_comp_seen"]["available"].add(avail)
            if "pending_transfer" in col_map:
                item["_comp_seen"].setdefault("pending_transfer", set()).add(transfer)
            for comp, cv in comps.items():
                item["_comp_seen"].setdefault(comp, set()).add(cv)
            if any(len(vals) > 1 for vals in item["_comp_seen"].values()):
                item["inventory_conflict"] = True
            if w_uncached or a_uncached:
                item["uncached_formula"] = True
            if seasonal_flag:
                item["is_seasonal"] = True

    out = []
    for k in sorted(grouped.keys()):
        it = grouped[k]
        # Clean helper fields only after transferring conflict metadata
        missing_grp = bool(it.pop("_missing_weekly_sales_in_group", False))
        row_idxs = it.pop("_row_indices", [])
        it.pop("_comp_seen", None)
        it["missing_weekly_sales_in_group"] = missing_grp
        it["_row_indices"] = row_idxs
        out.append(it)
    return out


def calculate_restock(rows: list[dict], coverage_weeks: float = 8.0) -> dict:
    results = []
    alerts = []
    total_eligible = 0
    total_review_required = 0
    total_raw_gap = 0
    total_if_double_deducted = 0

    ordered_rows = sorted(
        rows,
        key=lambda r: (str(r.get("store", "DEFAULT")), str(r.get("site", "DEFAULT")).upper(), str(r.get("asin", ""))),
    )

    for row in ordered_rows:
        store = str(row.get("store", "DEFAULT")).strip()
        site = str(row.get("site", "DEFAULT")).strip().upper()
        asin = str(row.get("asin", "")).strip()
        weekly_sales = row.get("weekly_sales")
        prev_weekly_sales = row.get("prev_weekly_sales")
        available = row.get("available")
        pending_transfer = row.get("pending_transfer")
        is_seasonal = parse_bool_strict(row.get("is_seasonal", False))
        uncached_formula = bool(row.get("uncached_formula", False))
        inv_conflict = bool(row.get("inventory_conflict", False))
        missing_ws_grp = bool(row.get("missing_weekly_sales_in_group", False))

        reasons: list[str] = []
        if uncached_formula:
            reasons.append("uncached_excel_formula")
        if inv_conflict:
            reasons.append("conflicting_inventory_snapshots")
        if available is None:
            reasons.append("missing_available_inventory")
        if weekly_sales is None:
            reasons.append("missing_weekly_sales")
        if missing_ws_grp:
            reasons.append("missing_weekly_sales_in_group")

        comp_keys = ("fbm_sellable", "fba_sellable", "pending_transfer", "reserved", "inbound")
        if available is not None and any(k in row and k != "pending_transfer" for k in comp_keys):
            comp_vals = [float(row.get(k) or 0.0) for k in comp_keys if row.get(k) is not None]
            if comp_vals and abs(sum(comp_vals) - float(available)) > 1e-6:
                reasons.append("inventory_formula_mismatch(G24)")
                alerts.append({
                    "store": store, "site": site, "asin": asin,
                    "type": "inventory_formula_mismatch",
                    "detail": f"available={available} != sum(components)={sum(comp_vals)}",
                })

        if available is not None and pending_transfer is not None and float(pending_transfer) > float(available):
            reasons.append("pending_transfer_exceeds_available(G24)")
            alerts.append({
                "store": store, "site": site, "asin": asin,
                "type": "pending_transfer_exceeds_available",
                "detail": f"pending_transfer={pending_transfer} > available={available}",
            })

        if is_seasonal:
            reasons.append("seasonal_item_requires_cutoff_review(G25)")

        raw_gap = None
        double_deduct_gap = None
        if weekly_sales is not None and available is not None:
            ws_f = float(weekly_sales)
            av_f = float(available)
            pt_f = float(pending_transfer or 0.0)
            raw_gap = int(round(max(0.0, ws_f * coverage_weeks - av_f)))
            double_deduct_gap = int(round(max(0.0, ws_f * coverage_weeks - av_f - pt_f)))

            if prev_weekly_sales is not None and float(prev_weekly_sales) > 0:
                ratio = ws_f / float(prev_weekly_sales)
                if ratio >= 2.0 and raw_gap > 0:
                    reasons.append(f"sales_spike_{ratio:.1f}x_vs_prev_week")

        needs_human_gate = len(reasons) > 0
        eligible_qty = 0 if needs_human_gate else (raw_gap or 0)
        review_qty = (raw_gap or 0) if needs_human_gate else 0

        total_eligible += eligible_qty
        total_review_required += review_qty
        if raw_gap is not None:
            total_raw_gap += raw_gap
        if double_deduct_gap is not None:
            total_if_double_deducted += double_deduct_gap

        results.append({
            "store": store,
            "site": site,
            "asin": asin,
            "weekly_sales": weekly_sales,
            "prev_weekly_sales": prev_weekly_sales,
            "available": available,
            "pending_transfer": pending_transfer,
            "raw_gap": raw_gap,
            "eligible_qty": eligible_qty,
            "review_required_qty": review_qty,
            "recommended_qty_no_double_deduct": raw_gap,
            "qty_if_double_deducted": double_deduct_gap,
            "needs_human_gate": needs_human_gate,
            "gate_reasons": reasons,
        })

    return {
        "coverage_weeks": coverage_weeks,
        "item_count": len(results),
        "total_eligible_qty": total_eligible,
        "total_review_required_qty": total_review_required,
        "total_raw_gap": total_raw_gap,
        "total_if_double_deducted_qty": total_if_double_deducted,
        "double_deduct_diff": total_raw_gap - total_if_double_deducted,
        "alerts": alerts,
        "items": results,
    }


def main():
    parser = argparse.ArgumentParser(description="Hardened restock calculator (v1.1).")
    parser.add_argument("--no-boot-check", action="store_true")
    parser.add_argument("--no-runtime", action="store_true")
    parser.add_argument("--runtime-root", default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--input", required=True)
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--weeks", type=float, default=8.0)
    args = parser.parse_args()

    if not args.no_boot_check:
        ok, issues = verify_protected_intact()
        if not ok:
            print(json.dumps({"error": "protected_kernel_tampered", "issues": issues}, ensure_ascii=False))
            sys.exit(1)

    in_path = Path(args.input)
    rt_root = Path(args.runtime_root).resolve() if args.runtime_root else None
    run_info = None
    if not args.no_runtime:
        run_info = begin_run(rt_root, workflow_id="restock", tool_name="restock_calc.py", task_id=args.task_id, input_path=in_path)

    cap_meta: dict = {}
    try:
        rows = load_rows(in_path, sheet=args.sheet, _capture_meta=cap_meta)
        row_idx_map = {(r["store"], r["site"], r["asin"]): r.get("_row_indices", []) for r in rows}
        out = calculate_restock(rows, coverage_weeks=args.weeks)
    except Exception as exc:
        if run_info:
            mslice = None
            if cap_meta.get("headers") and cap_meta.get("raw_rows"):
                mslice = build_minimal_slice(cap_meta["headers"], cap_meta["raw_rows"], [0], cap_meta.get("key_col_indices"))
            finish_run(
                rt_root,
                run_id=run_info["run_id"],
                status="error",
                exit_code=2,
                error_message=str(exc),
                minimal_slice=mslice,
            )
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(2)

    if run_info:
        anomalies = []
        offending_row_indices: list[int] = []
        ok_cnt = 0
        rev_cnt = 0
        for it in out["items"]:
            if it["needs_human_gate"]:
                rev_cnt += 1
                for rsn in it["gate_reasons"]:
                    if rsn not in anomalies:
                        anomalies.append(rsn)
                offending_row_indices.extend(row_idx_map.get((it["store"], it["site"], it["asin"]), []))
            else:
                ok_cnt += 1
        mslice = None
        if anomalies and cap_meta.get("headers") and cap_meta.get("raw_rows"):
            mslice = build_minimal_slice(
                cap_meta["headers"],
                cap_meta["raw_rows"],
                offending_row_indices,
                cap_meta.get("key_col_indices"),
            )
        finish_run(
            rt_root,
            run_id=run_info["run_id"],
            status="ok",
            exit_code=0,
            input_count=len(out["items"]),
            ok_count=ok_cnt,
            review_count=rev_cnt,
            anomalies=anomalies,
            minimal_slice=mslice,
        )
        out["task_id"] = run_info["task_id"]
        out["run_id"] = run_info["run_id"]

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
