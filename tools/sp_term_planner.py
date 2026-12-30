#!/usr/bin/env python3
"""Deterministic SP search-term deduplication, ACOS safety check, and campaign batch planner."""

import argparse
import csv
import json
from pathlib import Path


def acos_safety_line(margin_pct: float | None) -> float | None:
    if margin_pct is None:
        return None
    if margin_pct < 10.0:
        return 20.0
    if margin_pct <= 15.0:
        return 25.0
    return 30.0


def normalize_term(term: str) -> str:
    return " ".join(term.strip().lower().split())


def load_terms_from_file(path: Path) -> list[str]:
    suffix = path.suffix.lower()
    terms = []
    if suffix == ".txt":
        for line in path.read_text(encoding="utf-8").splitlines():
            t = normalize_term(line)
            if t:
                terms.append(t)
    elif suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            col = None
            for candidate in ["客户搜索词", "用户搜索词", "搜索词", "Customer Search Term", "term", "keyword"]:
                if reader.fieldnames and candidate in reader.fieldnames:
                    col = candidate
                    break
            if col is None and reader.fieldnames:
                col = reader.fieldnames[0]
            for row in reader:
                t = normalize_term(str(row.get(col, "")))
                if t:
                    terms.append(t)
    elif suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        ws = wb[wb.sheetnames[0]]
        headers = [str(ws.cell(1, c).value or "").strip() for c in range(1, ws.max_column + 1)]
        col_idx = 1
        for idx, h in enumerate(headers, 1):
            if h in {"客户搜索词", "用户搜索词", "搜索词", "Customer Search Term", "term", "keyword"}:
                col_idx = idx
                break
        start_row = 2 if headers[col_idx - 1] in {"客户搜索词", "用户搜索词", "搜索词", "Customer Search Term", "term", "keyword"} else 1
        for r in range(start_row, ws.max_row + 1):
            val = ws.cell(r, col_idx).value
            if val is not None:
                t = normalize_term(str(val))
                if t:
                    terms.append(t)
    return terms


def main():
    parser = argparse.ArgumentParser(description="Deduplicate SP search terms and build BROAD/EXACT campaign groups.")
    parser.add_argument("--terms", required=True, help="Input .txt/.csv/.xlsx of candidate search terms")
    parser.add_argument("--existing", default=None, help="Optional .txt/.csv/.xlsx of already-targeted or excluded terms")
    parser.add_argument("--sku-prefix", required=True, help="Campaign naming prefix, e.g. 'WS-OBD2 Scanner-V500'")
    parser.add_argument("--asin", default="", help="Product ASIN")
    parser.add_argument("--start-group", type=int, default=21, help="Starting group number (default 21)")
    parser.add_argument("--batch-size", type=int, default=10, help="Max keywords per campaign batch (default 10)")
    parser.add_argument("--broad-bid", type=float, default=0.35, help="Default BROAD bid in GBP (default 0.35)")
    parser.add_argument("--exact-bid", type=float, default=0.45, help="Default EXACT bid in GBP (default 0.45)")
    parser.add_argument("--budget", type=float, default=5.0, help="Daily budget per campaign in GBP (default 5.0)")
    parser.add_argument("--margin-pct", type=float, default=None, help="Optional 30-day gross margin %% for ACOS safety line")
    parser.add_argument("--out-json", default=None, help="Optional path to write machine-readable proposal JSON")
    args = parser.parse_args()

    raw_terms = load_terms_from_file(Path(args.terms))
    existing_set = set(load_terms_from_file(Path(args.existing))) if args.existing else set()

    seen = set()
    kept = []
    skipped_existing = []
    duplicates_removed = 0

    for t in raw_terms:
        if t in seen:
            duplicates_removed += 1
            continue
        seen.add(t)
        if t in existing_set:
            skipped_existing.append(t)
            continue
        kept.append(t)

    campaigns = []
    group_num = args.start_group
    for i in range(0, len(kept), args.batch_size):
        batch = kept[i : i + args.batch_size]
        for match_type, bid in [("BROAD", args.broad_bid), ("EXACT", args.exact_bid)]:
            campaigns.append({
                "campaign_name": f"{args.sku_prefix}-{match_type}-{group_num}",
                "ad_group_name": f"{args.sku_prefix}-{match_type}-{group_num}",
                "match_type": match_type,
                "bidding_strategy": "FIXED_BIDS",
                "daily_budget_gbp": args.budget,
                "top_of_search_modifier_pct": 0,
                "default_bid_gbp": bid,
                "keyword_count": len(batch),
                "keywords": batch,
            })
        group_num += 1

    proposal = {
        "status": "draft_pending_human_approval",
        "asin": args.asin,
        "sku_prefix": args.sku_prefix,
        "acos_safety_line_pct": acos_safety_line(args.margin_pct),
        "summary": {
            "raw_count": len(raw_terms),
            "duplicates_removed": duplicates_removed,
            "skipped_existing_count": len(skipped_existing),
            "new_candidate_count": len(kept),
            "campaign_count": len(campaigns),
        },
        "skipped_existing": skipped_existing,
        "campaigns": campaigns,
    }

    if args.out_json:
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(proposal, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(proposal, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
