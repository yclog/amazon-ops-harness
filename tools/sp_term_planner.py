#!/usr/bin/env python3
"""Deterministic SP search-term deduplication, Lingxing metric aggregation, ACOS safety scan, and batch planner."""

import argparse
import csv
import json
from pathlib import Path

TERM_HEADERS = {"客户搜索词", "用户搜索词", "搜索词", "Customer Search Term", "Search Term", "term", "keyword"}
CLICK_HEADERS = {"点击", "点击量", "Clicks", "clicks"}
SPEND_HEADERS = {"花费", "广告花费", "支出", "Spend", "spend"}
SALES_HEADERS = {"广告销售额", "销售额", "Sales", "sales"}
ORDER_HEADERS = {"广告订单", "订单", "订单量", "Orders", "orders"}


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


def to_float(val) -> float:
    if val is None:
        return 0.0
    s = str(val).strip().replace(",", "").replace("£", "").replace("$", "").replace("€", "").replace("%", "")
    if s in ("", "-", "--", "None"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def find_col(headers: list[str], candidates: set[str]) -> int | None:
    for idx, h in enumerate(headers):
        hs = str(h or "").strip()
        if hs in candidates or hs.lower() in {c.lower() for c in candidates}:
            return idx
    return None


def load_term_records(path: Path, sheet: str | None = None) -> tuple[list[dict], bool]:
    """Returns (records, has_metrics)."""
    suffix = path.suffix.lower()
    if suffix == ".txt":
        recs = []
        for line in path.read_text(encoding="utf-8").splitlines():
            t = normalize_term(line)
            if t:
                recs.append({"term": t})
        return recs, False

    rows = []
    headers = []
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            raw = list(csv.reader(f))
            if not raw:
                return [], False
            headers = raw[0]
            rows = raw[1:]
    elif suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        ws = wb[sheet or wb.sheetnames[0]]
        raw = list(ws.iter_rows(values_only=True))
        if not raw:
            return [], False
        headers = [str(c or "").strip() for c in raw[0]]
        rows = raw[1:]
    else:
        raise ValueError(f"Unsupported file format: {suffix}")

    term_idx = find_col(headers, TERM_HEADERS)
    if term_idx is None:
        # Treat first column as plain list (include header row if not obviously a label)
        term_idx = 0
        all_rows = [headers] + list(rows)
        recs = []
        for r in all_rows:
            if r and len(r) > 0 and r[0] is not None:
                t = normalize_term(str(r[0]))
                if t:
                    recs.append({"term": t})
        return recs, False

    c_idx = find_col(headers, CLICK_HEADERS)
    sp_idx = find_col(headers, SPEND_HEADERS)
    sa_idx = find_col(headers, SALES_HEADERS)
    o_idx = find_col(headers, ORDER_HEADERS)
    has_metrics = any(x is not None for x in (c_idx, sp_idx, sa_idx, o_idx))

    recs = []
    for r in rows:
        if not r or term_idx >= len(r) or r[term_idx] is None:
            continue
        t = normalize_term(str(r[term_idx]))
        if not t:
            continue
        rec = {"term": t}
        if has_metrics:
            rec["clicks"] = int(round(to_float(r[c_idx]))) if (c_idx is not None and c_idx < len(r)) else 0
            rec["spend"] = to_float(r[sp_idx]) if (sp_idx is not None and sp_idx < len(r)) else 0.0
            rec["sales"] = to_float(r[sa_idx]) if (sa_idx is not None and sa_idx < len(r)) else 0.0
            rec["orders"] = int(round(to_float(r[o_idx]))) if (o_idx is not None and o_idx < len(r)) else 0
        recs.append(rec)
    return recs, has_metrics


def main():
    parser = argparse.ArgumentParser(description="Deduplicate & aggregate Lingxing SP search terms and build BROAD/EXACT campaign groups.")
    parser.add_argument("--terms", required=True, help="Input .txt/.csv/.xlsx of candidate search terms (supports Lingxing metric columns)")
    parser.add_argument("--sheet", default=None, help="Optional Excel sheet name")
    parser.add_argument("--existing", default=None, help="Optional .txt/.csv/.xlsx of already-targeted or excluded terms")
    parser.add_argument("--sku-prefix", required=True, help="Campaign naming prefix, e.g. 'WS-OBD2 Scanner-V500'")
    parser.add_argument("--asin", default="", help="Product ASIN")
    parser.add_argument("--start-group", type=int, default=21, help="Starting group number (default 21)")
    parser.add_argument("--batch-size", type=int, default=10, help="Max keywords per campaign batch (default 10)")
    parser.add_argument("--broad-bid", type=float, default=0.35, help="Default BROAD bid in GBP (default 0.35)")
    parser.add_argument("--exact-bid", type=float, default=0.45, help="Default EXACT bid in GBP (default 0.45)")
    parser.add_argument("--budget", type=float, default=5.0, help="Daily budget per campaign in GBP (default 5.0)")
    parser.add_argument("--margin-pct", type=float, default=None, help="Optional 30-day gross margin %% for ACOS safety line")
    parser.add_argument("--bleeder-clicks", type=int, default=8, help="Flag zero-order terms with clicks >= N (default 8)")
    parser.add_argument("--out-json", default=None, help="Optional path to write machine-readable proposal JSON")
    args = parser.parse_args()

    raw_recs, has_metrics = load_term_records(Path(args.terms), sheet=args.sheet)
    existing_set = set()
    if args.existing:
        ex_recs, _ = load_term_records(Path(args.existing))
        existing_set = {r["term"] for r in ex_recs}

    safety_line = acos_safety_line(args.margin_pct)
    agg: dict[str, dict] = {}
    order_seen = []
    duplicates_merged = 0

    for r in raw_recs:
        t = r["term"]
        if t not in agg:
            order_seen.append(t)
            agg[t] = {
                "term": t,
                "clicks": r.get("clicks", 0),
                "spend": r.get("spend", 0.0),
                "sales": r.get("sales", 0.0),
                "orders": r.get("orders", 0),
            }
        else:
            duplicates_merged += 1
            agg[t]["clicks"] += r.get("clicks", 0)
            agg[t]["spend"] += r.get("spend", 0.0)
            agg[t]["sales"] += r.get("sales", 0.0)
            agg[t]["orders"] += r.get("orders", 0)

    kept = []
    skipped_existing = []
    review_alerts = []

    for t in order_seen:
        stat = agg[t]
        if has_metrics:
            # Never average row ACOS; always sum(spend) / sum(sales)
            acos_pct = round(100.0 * stat["spend"] / stat["sales"], 2) if stat["sales"] > 0 else None
            stat["acos_pct"] = acos_pct
            stat["spend"] = round(stat["spend"], 2)
            stat["sales"] = round(stat["sales"], 2)

            if stat["orders"] == 0 and stat["clicks"] >= args.bleeder_clicks:
                review_alerts.append({**stat, "alert": f"zero_orders_with_{stat['clicks']}_clicks"})
            elif safety_line is not None and acos_pct is not None and acos_pct > safety_line:
                review_alerts.append({**stat, "alert": f"acos_{acos_pct}%_above_safety_{safety_line}%"})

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
        "has_metrics": has_metrics,
        "acos_safety_line_pct": safety_line,
        "summary": {
            "raw_row_count": len(raw_recs),
            "duplicates_merged": duplicates_merged,
            "skipped_existing_count": len(skipped_existing),
            "new_candidate_count": len(kept),
            "review_alert_count": len(review_alerts),
            "campaign_count": len(campaigns),
        },
        "review_alerts": review_alerts,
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
