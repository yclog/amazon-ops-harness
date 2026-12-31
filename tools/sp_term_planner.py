#!/usr/bin/env python3
"""Hardened SP search-term planner: locale-aware currency parsing, strict header matching, memory linking, and safe bucketing."""

import argparse
import csv
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.memory_store import MemoryStore
from kernel.release_gate import verify_protected_intact

# Strict priority order: customer search term ALWAYS beats generic 'keyword'
SEARCH_TERM_PRIORITY = [
    "客户搜索词", "用户搜索词", "买家搜索词", "搜索词",
    "Customer Search Term", "Search Term", "customer_search_term", "term", "keyword",
]
CLICK_HEADERS = {"点击", "点击量", "Clicks", "clicks"}
SPEND_HEADERS = {"花费", "广告花费", "支出", "Spend", "spend"}
# Prioritized: attributed ad columns beat generic totals when a Lingxing export carries both.
SALES_PRIORITY = ["广告销售额", "7天广告销售额", "Sales", "销售额"]
ORDER_PRIORITY = ["广告订单", "广告订单量", "7天广告订单", "Orders", "订单量", "订单"]

CURRENCY_SYMBOLS = {"£": "GBP", "€": "EUR", "$": "USD", "¥": "CNY"}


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


def parse_locale_money(val) -> tuple[float | None, str | None]:
    """Parse UK ('£1,234.56') and EU ('€1,23', '1.234,56 €') values safely without 100x inflation."""
    if val is None:
        return None, None
    raw = str(val).strip()
    if raw in ("", "-", "--", "None", "null"):
        return None, None

    currency = None
    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in raw:
            currency = code
            raw = raw.replace(sym, "")
    raw = raw.replace("%", "").replace("\u00a0", "").replace(" ", "").strip()

    # Determine decimal separator from comma/dot layout
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            # EU style: 1.234,56
            raw = raw.replace(".", "").replace(",", ".")
        else:
            # UK/US style: 1,234.56
            raw = raw.replace(",", "")
    elif "," in raw:
        # Check if comma acts as decimal separator (e.g. 1,23 or 12,5) vs thousands (1,234)
        parts = raw.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            raw = raw.replace(",", ".")
        else:
            raw = raw.replace(",", "")

    try:
        return float(raw), currency
    except ValueError as exc:
        raise ValueError(f"Unparseable numeric value: {val!r}") from exc


def find_prioritized_col(headers: list[str], priority_list: list[str]) -> int | None:
    cleaned = [str(h or "").strip() for h in headers]
    for target in priority_list:
        matches = [i for i, h in enumerate(cleaned) if h == target or h.lower() == target.lower()]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous duplicate column header matching {target!r}: indices {matches}")
        if len(matches) == 1:
            return matches[0]
    return None


def find_unique_col(headers: list[str], candidates: set[str]) -> int | None:
    cleaned = [str(h or "").strip() for h in headers]
    low_cands = {c.lower() for c in candidates}
    matches = [i for i, h in enumerate(cleaned) if h in candidates or h.lower() in low_cands]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous duplicate column header matching {sorted(candidates)}: indices {matches}")
    return matches[0] if len(matches) == 1 else None


def load_term_records(path: Path, sheet: str | None = None, allow_plain_txt: bool = True) -> tuple[list[dict], bool, bool, set[str]]:
    """Returns (records, has_metrics, has_orders_col, currencies_seen)."""
    suffix = path.suffix.lower()
    if suffix == ".txt":
        if not allow_plain_txt:
            raise ValueError("Plain .txt not allowed for this input")
        recs = [{"term": normalize_term(ln)} for ln in path.read_text(encoding="utf-8").splitlines() if normalize_term(ln)]
        return recs, False, False, set()

    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            raw = list(csv.reader(f))
    elif suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        ws = wb[sheet or wb.sheetnames[0]]
        raw = list(ws.iter_rows(values_only=True))
    else:
        raise ValueError(f"Unsupported file format: {suffix}")

    if not raw:
        raise ValueError("Input file is empty")
    headers = [str(c or "").strip() for c in raw[0]]
    rows = raw[1:]

    term_idx = find_prioritized_col(headers, SEARCH_TERM_PRIORITY)
    if term_idx is None:
        raise ValueError(f"Cannot identify search-term column in headers {headers}; refusing to guess (B09/P1-04)")

    c_idx = find_unique_col(headers, CLICK_HEADERS)
    sp_idx = find_unique_col(headers, SPEND_HEADERS)
    sa_idx = find_prioritized_col(headers, SALES_PRIORITY)
    o_idx = find_prioritized_col(headers, ORDER_PRIORITY)
    has_metrics = any(x is not None for x in (c_idx, sp_idx, sa_idx, o_idx))
    has_orders_col = o_idx is not None
    currencies: set[str] = set()

    recs = []
    for r in rows:
        if not r or term_idx >= len(r) or r[term_idx] is None:
            continue
        t = normalize_term(str(r[term_idx]))
        if not t:
            continue
        rec: dict = {"term": t}
        if has_metrics:
            clicks_val, _ = parse_locale_money(r[c_idx]) if (c_idx is not None and c_idx < len(r)) else (None, None)
            spend_val, sp_cur = parse_locale_money(r[sp_idx]) if (sp_idx is not None and sp_idx < len(r)) else (None, None)
            sales_val, sa_cur = parse_locale_money(r[sa_idx]) if (sa_idx is not None and sa_idx < len(r)) else (None, None)
            orders_val, _ = parse_locale_money(r[o_idx]) if (o_idx is not None and o_idx < len(r)) else (None, None)
            for cur in (sp_cur, sa_cur):
                if cur:
                    currencies.add(cur)
            rec["clicks"] = int(round(clicks_val)) if clicks_val is not None else None
            rec["spend"] = spend_val
            rec["sales"] = sales_val
            rec["orders"] = int(round(orders_val)) if (has_orders_col and orders_val is not None) else None
        recs.append(rec)
    return recs, has_metrics, has_orders_col, currencies


def main():
    parser = argparse.ArgumentParser(description="Hardened SP search-term planner (v1.0).")
    parser.add_argument("--no-boot-check", action="store_true")
    parser.add_argument("--terms", required=True)
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--existing", default=None)
    parser.add_argument("--product-id", default=None, help="Load margin, incompatible keywords, and stock cover from memory_store")
    parser.add_argument("--memory-root", default=None)
    parser.add_argument("--sku-prefix", required=True)
    parser.add_argument("--asin", default="")
    parser.add_argument("--start-group", type=int, default=21)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--broad-bid", type=float, default=0.35)
    parser.add_argument("--exact-bid", type=float, default=0.45)
    parser.add_argument("--budget", type=float, default=5.0)
    parser.add_argument("--margin-pct", type=float, default=None)
    parser.add_argument("--bleeder-clicks", type=int, default=8)
    parser.add_argument("--exclude-tokens", default="", help="Comma-separated incompatible tokens, e.g. 'motorcycle,electric car'")
    parser.add_argument("--out-json", default=None)
    args = parser.parse_args()

    if not args.no_boot_check:
        ok, issues = verify_protected_intact()
        if not ok:
            print(json.dumps({"error": "protected_kernel_tampered", "issues": issues}, ensure_ascii=False))
            sys.exit(1)

    margin_pct = args.margin_pct
    incompatible_tokens = {t.strip().lower() for t in args.exclude_tokens.split(",") if t.strip()}
    stockout_warning = None

    if args.product_id:
        store = MemoryStore(Path(args.memory_root) if args.memory_root else None)
        ctx = store.query_active(entity_id=args.product_id)
        for pf in ctx["product_facts"]:
            p = pf["payload"]
            for tok in p.get("incompatible_keywords", []):
                incompatible_tokens.add(str(tok).strip().lower())
        for snap in ctx["derived_snapshots"]:
            sp = snap["payload"]
            if margin_pct is None and sp.get("gross_margin_30d_ratio") is not None:
                margin_pct = float(sp["gross_margin_30d_ratio"]) * 100.0
            doc = sp.get("days_of_cover")
            if doc is not None and float(doc) < 10.0:
                stockout_warning = f"Low days_of_cover ({doc}d < 10d): hold budget expansion until restocked"

    try:
        raw_recs, has_metrics, has_orders_col, currencies = load_term_records(Path(args.terms), sheet=args.sheet)
        if len(currencies) > 1:
            raise ValueError(f"Mixed currencies detected in same report: {sorted(currencies)} (B10)")
        existing_set: set[str] = set()
        if args.existing:
            ex_recs, _, _, _ = load_term_records(Path(args.existing))
            existing_set = {r["term"] for r in ex_recs}
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(2)

    safety_line = acos_safety_line(margin_pct)
    agg: dict[str, dict] = {}
    order_seen: list[str] = []
    duplicates_merged = 0

    for r in raw_recs:
        t = r["term"]
        if t not in agg:
            order_seen.append(t)
            agg[t] = {
                "term": t,
                "clicks": r.get("clicks"),
                "spend": r.get("spend"),
                "sales": r.get("sales"),
                "orders": r.get("orders"),
            }
        else:
            duplicates_merged += 1
            for k in ("clicks", "spend", "sales", "orders"):
                rv = r.get(k)
                if rv is not None:
                    agg[t][k] = (agg[t][k] or 0) + rv

    eligible_terms: list[dict] = []
    pending_review_terms: list[dict] = []
    excluded_terms: list[dict] = []
    skipped_existing: list[str] = []

    for t in order_seen:
        stat = dict(agg[t])
        if has_metrics:
            spend = stat["spend"]
            sales = stat["sales"]
            # Use raw unrounded ratio for safety comparison, format only at output
            acos_raw = (100.0 * spend / sales) if (spend is not None and sales is not None and sales > 0) else None
            stat["acos_pct"] = round(acos_raw, 2) if acos_raw is not None else None
            stat["spend"] = round(spend, 2) if spend is not None else None
            stat["sales"] = round(sales, 2) if sales is not None else None
        else:
            acos_raw = None

        matched_bad = [tok for tok in sorted(incompatible_tokens) if tok in t]
        if matched_bad:
            excluded_terms.append({**stat, "reason": f"incompatible_token:{matched_bad}"})
            continue
        if t in existing_set:
            skipped_existing.append(t)
            continue

        alerts = []
        if has_metrics:
            if has_orders_col and stat["orders"] == 0 and (stat["clicks"] or 0) >= args.bleeder_clicks:
                alerts.append(f"zero_orders_with_{stat['clicks']}_clicks")
            elif not has_orders_col and (stat["clicks"] or 0) >= args.bleeder_clicks and (stat["sales"] is None or stat["sales"] == 0):
                alerts.append(f"orders_column_missing_with_{stat['clicks']}_clicks")
            if safety_line is not None and acos_raw is not None and acos_raw > safety_line:
                alerts.append(f"acos_{stat['acos_pct']}%_above_safety_{safety_line}%")
            if (stat["spend"] or 0) > 0 and (stat["sales"] is None or stat["sales"] == 0):
                alerts.append(f"spend_with_no_attributed_sales({stat['spend']})")

        if alerts:
            pending_review_terms.append({**stat, "alerts": alerts})
        else:
            eligible_terms.append(stat)

    # ONLY eligible_terms enter campaign drafts! (Fixes P1-04)
    eligible_names = [x["term"] for x in eligible_terms]
    campaigns = []
    group_num = args.start_group
    for i in range(0, len(eligible_names), args.batch_size):
        batch = eligible_names[i : i + args.batch_size]
        for match_type, bid in [("BROAD", args.broad_bid), ("EXACT", args.exact_bid)]:
            campaigns.append({
                "campaign_name": f"{args.sku_prefix}-{match_type}-{group_num}",
                "ad_group_name": f"{args.sku_prefix}-{match_type}-{group_num}",
                "match_type": match_type,
                "bidding_strategy": "FIXED_BIDS",
                "currency": sorted(currencies)[0] if len(currencies) == 1 else None,
                "daily_budget": args.budget,
                "top_of_search_modifier_pct": 0,
                "default_bid": bid,
                "keyword_count": len(batch),
                "keywords": batch,
            })
        group_num += 1

    currency_out = sorted(currencies)[0] if len(currencies) == 1 else None
    proposal = {
        "status": "draft_pending_human_approval",
        "asin": args.asin,
        "product_id": args.product_id,
        "sku_prefix": args.sku_prefix,
        "currencies_seen": sorted(currencies),
        "has_metrics": has_metrics,
        "has_orders_col": has_orders_col,
        "acos_safety_line_pct": safety_line,
        "stockout_warning": stockout_warning,
        "summary": {
            "raw_row_count": len(raw_recs),
            "duplicates_merged": duplicates_merged,
            "skipped_existing_count": len(skipped_existing),
            "eligible_count": len(eligible_terms),
            "pending_review_count": len(pending_review_terms),
            "excluded_count": len(excluded_terms),
            "campaign_count": len(campaigns),
        },
        "skipped_existing": skipped_existing,
        "eligible_terms": eligible_terms,
        "pending_review_terms": pending_review_terms,
        "excluded_terms": excluded_terms,
        "campaigns": campaigns,
    }

    if args.out_json:
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(proposal, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(proposal, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
