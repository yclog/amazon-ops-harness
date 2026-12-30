#!/usr/bin/env python3
"""Deterministic restock calculator supporting Lingxing .xlsx/.csv and .json inputs."""

import argparse
import csv
import json
from pathlib import Path

COL_ALIASES = {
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

SEASONAL_KEYWORDS = ("节日", "季节", "圣诞", "万圣", "seasonal", "holiday", "christmas")


def to_float(val, default=0.0):
    if val is None or str(val).strip() in ("", "-", "--", "None"):
        return default
    s = str(val).strip().replace(",", "").replace("%", "")
    try:
        return float(s)
    except ValueError:
        return default


def map_headers(headers: list[str]) -> dict[str, int]:
    mapping = {}
    cleaned = [str(h or "").strip() for h in headers]
    for key, aliases in COL_ALIASES.items():
        for alias in aliases:
            for idx, h in enumerate(cleaned):
                if h == alias or h.lower() == alias.lower():
                    mapping[key] = idx
                    break
            if key in mapping:
                break
    return mapping


def load_rows(path: Path, sheet: str | None = None) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))

    raw_rows = []
    headers = []
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = list(csv.reader(f))
            if not reader:
                return []
            headers = reader[0]
            raw_rows = reader[1:]
    elif suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        ws = wb[sheet or wb.sheetnames[0]]
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return []
        headers = [str(c or "").strip() for c in all_rows[0]]
        raw_rows = all_rows[1:]
    else:
        raise ValueError(f"Unsupported input format: {suffix}")

    col_map = map_headers(headers)
    if "asin" not in col_map:
        raise ValueError(f"Could not find ASIN column in headers: {headers}")

    # Aggregate segmented sales per ASIN while taking inventory snapshot only once per ASIN
    by_asin: dict[str, dict] = {}
    for row in raw_rows:
        if not row or col_map["asin"] >= len(row):
            continue
        asin = str(row[col_map["asin"]] or "").strip()
        if not asin:
            continue

        def get_col(k):
            idx = col_map.get(k)
            return row[idx] if (idx is not None and idx < len(row)) else None

        wsales = to_float(get_col("weekly_sales"), 0.0)
        tag_str = str(get_col("tag") or "").strip()
        seasonal_flag = bool(get_col("is_seasonal")) or any(k in tag_str.lower() for k in SEASONAL_KEYWORDS)

        if asin not in by_asin:
            item = {
                "asin": asin,
                "weekly_sales": wsales,
                "available": to_float(get_col("available"), 0.0),
                "pending_transfer": to_float(get_col("pending_transfer"), 0.0),
                "is_seasonal": seasonal_flag,
            }
            if "prev_weekly_sales" in col_map:
                p = get_col("prev_weekly_sales")
                if p is not None and str(p).strip() != "":
                    item["prev_weekly_sales"] = to_float(p, 0.0)
            for comp in ("fbm_sellable", "fba_sellable", "reserved", "inbound"):
                if comp in col_map:
                    item[comp] = to_float(get_col(comp), 0.0)
            by_asin[asin] = item
        else:
            by_asin[asin]["weekly_sales"] += wsales
            if seasonal_flag:
                by_asin[asin]["is_seasonal"] = True

    return list(by_asin.values())


def calculate_restock(rows: list[dict], coverage_weeks: float = 8.0) -> dict:
    results = []
    alerts = []
    total_recommended = 0
    total_if_double_deducted = 0

    for row in rows:
        asin = str(row.get("asin", "")).strip()
        weekly_sales = float(row.get("weekly_sales", 0) or 0)
        prev_weekly_sales = row.get("prev_weekly_sales")
        available = float(row.get("available", 0) or 0)
        pending_transfer = float(row.get("pending_transfer", 0) or 0)
        fbm = float(row.get("fbm_sellable", 0) or 0)
        fba = float(row.get("fba_sellable", 0) or 0)
        reserved = float(row.get("reserved", 0) or 0)
        inbound = float(row.get("inbound", 0) or 0)
        is_seasonal = bool(row.get("is_seasonal", False))

        components_supplied = any(k in row for k in ("fbm_sellable", "fba_sellable", "reserved", "inbound"))
        comp_sum = fbm + fba + pending_transfer + reserved + inbound
        available_includes_transfer = True
        if components_supplied and abs(comp_sum - available) > 1e-6:
            available_includes_transfer = False
            alerts.append({
                "asin": asin,
                "type": "inventory_formula_mismatch",
                "detail": f"available={available} != sum(components)={comp_sum}; verify pending_transfer definition (G24)",
            })

        raw_gap = max(0.0, weekly_sales * coverage_weeks - available)
        double_deduct_gap = max(0.0, weekly_sales * coverage_weeks - available - pending_transfer)

        needs_human_gate = False
        reasons = []
        if is_seasonal:
            needs_human_gate = True
            reasons.append("seasonal_item_requires_cutoff_review(G25)")
        if prev_weekly_sales is not None and float(prev_weekly_sales) > 0:
            ratio = weekly_sales / float(prev_weekly_sales)
            if ratio >= 2.0 and raw_gap > 0:
                needs_human_gate = True
                reasons.append(f"sales_spike_{ratio:.1f}x_vs_prev_week")

        rec = int(round(raw_gap))
        total_recommended += rec
        total_if_double_deducted += int(round(double_deduct_gap))

        results.append({
            "asin": asin,
            "weekly_sales": weekly_sales,
            "available": available,
            "pending_transfer": pending_transfer,
            "available_includes_transfer": available_includes_transfer,
            "recommended_qty_no_double_deduct": rec,
            "qty_if_double_deducted": int(round(double_deduct_gap)),
            "needs_human_gate": needs_human_gate,
            "gate_reasons": reasons,
        })

    return {
        "coverage_weeks": coverage_weeks,
        "item_count": len(results),
        "total_recommended_qty": total_recommended,
        "total_if_double_deducted_qty": total_if_double_deducted,
        "double_deduct_diff": total_recommended - total_if_double_deducted,
        "alerts": alerts,
        "items": results,
    }


def main():
    parser = argparse.ArgumentParser(description="Calculate restock gaps from .xlsx/.csv/.json with double-deduction guard & seasonal gate.")
    parser.add_argument("--input", required=True, help="Path to Lingxing .xlsx/.csv or .json file")
    parser.add_argument("--sheet", default=None, help="Optional Excel sheet name")
    parser.add_argument("--weeks", type=float, default=8.0, help="Target coverage weeks (default 8.0)")
    args = parser.parse_args()

    rows = load_rows(Path(args.input), sheet=args.sheet)
    out = calculate_restock(rows, coverage_weeks=args.weeks)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
