#!/usr/bin/env python3
"""Deterministic restock calculator preventing double-deduction of pending transfers & flagging seasonal spikes."""

import argparse
import json
from pathlib import Path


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

        # Check component reconciliation when components are supplied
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
    parser = argparse.ArgumentParser(description="Calculate restock gaps with double-deduction guard & seasonal gate.")
    parser.add_argument("--input", required=True, help="JSON list of ASIN inventory/sales objects")
    parser.add_argument("--weeks", type=float, default=8.0, help="Target coverage weeks (default 8.0)")
    args = parser.parse_args()

    rows = json.loads(Path(args.input).read_text(encoding="utf-8"))
    out = calculate_restock(rows, coverage_weeks=args.weeks)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
