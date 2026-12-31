#!/usr/bin/env python3
"""Hardened SP search-term planner: locale parsing, attribution priority, site-scoped memory, decision IDs & runtime."""

import argparse
import csv
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.memory_store import MemoryStore
from kernel.release_gate import verify_protected_intact
from kernel.tool_runtime import begin_run, finish_run, get_active_build_info

SEARCH_TERM_PRIORITY = [
    "客户搜索词", "用户搜索词", "买家搜索词", "搜索词",
    "Customer Search Term", "Search Term", "customer_search_term", "term", "keyword",
]
CLICK_HEADERS = {"点击", "点击量", "Clicks", "clicks"}
SPEND_HEADERS = {"花费", "广告花费", "支出", "Spend", "spend"}
SALES_PRIORITY = ["广告销售额", "7天广告销售额", "Sales", "销售额"]
ORDER_PRIORITY = ["广告订单", "广告订单量", "7天广告订单", "Orders", "订单量", "订单"]
CAMPAIGN_HEADERS = {"广告活动", "活动", "Campaign", "campaign_name"}
ADGROUP_HEADERS = {"广告组", "Ad Group", "ad_group_name"}
DATE_WINDOW_HEADERS = {"时间范围", "日期范围", "日期", "Date", "date_window"}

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
    """Parse UK ('£1,234.56') and EU ('€1,23', '1.234,56 €', '€1,234') safely."""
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

    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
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
    camp_idx = find_unique_col(headers, CAMPAIGN_HEADERS)
    ag_idx = find_unique_col(headers, ADGROUP_HEADERS)
    dw_idx = find_unique_col(headers, DATE_WINDOW_HEADERS)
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
        if camp_idx is not None and camp_idx < len(r) and r[camp_idx]:
            rec["source_campaign"] = str(r[camp_idx]).strip()
        if ag_idx is not None and ag_idx < len(r) and r[ag_idx]:
            rec["source_ad_group"] = str(r[ag_idx]).strip()
        if dw_idx is not None and dw_idx < len(r) and r[dw_idx]:
            rec["date_window"] = str(r[dw_idx]).strip()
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
    parser = argparse.ArgumentParser(description="Hardened SP search-term planner (v1.1).")
    parser.add_argument("--no-boot-check", action="store_true")
    parser.add_argument("--no-runtime", action="store_true")
    parser.add_argument("--runtime-root", default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--terms", required=True)
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--existing", default=None)
    parser.add_argument("--product-id", default=None)
    parser.add_argument("--site", default=None)
    parser.add_argument("--store", default=None)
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
    parser.add_argument("--exclude-tokens", default="")
    parser.add_argument("--out-json", default=None)
    args = parser.parse_args()

    if not args.no_boot_check:
        ok, issues = verify_protected_intact()
        if not ok:
            print(json.dumps({"error": "protected_kernel_tampered", "issues": issues}, ensure_ascii=False))
            sys.exit(1)

    rt_root = Path(args.runtime_root).resolve() if args.runtime_root else None
    run_info = None
    if not args.no_runtime:
        run_info = begin_run(rt_root, workflow_id="sp_ads", tool_name="sp_term_planner.py", task_id=args.task_id, input_path=Path(args.terms))

    margin_pct = args.margin_pct
    incompatible_tokens = {t.strip().lower() for t in args.exclude_tokens.split(",") if t.strip()}
    stockout_warning = None
    stale_snapshot_warning = None

    if args.product_id:
        store = MemoryStore(Path(args.memory_root) if args.memory_root else None)
        # P1-10: Pass site into query_active so site-scoped memories never leak across sites
        ctx = store.query_active(namespace="sp_ads", entity_id=args.product_id, site=args.site)
        for pf in ctx["product_facts"]:
            p = pf["payload"]
            for tok in p.get("incompatible_keywords", []):
                incompatible_tokens.add(str(tok).strip().lower())
        if ctx["derived_snapshots"]:
            snap = ctx["derived_snapshots"][0]  # latest snapshot only
            sp = snap["payload"]
            obs_date_str = sp.get("observed_date")
            is_fresh = True
            if obs_date_str:
                try:
                    obs_dt = datetime.strptime(obs_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                    age_days = (datetime.now(timezone.utc) - obs_dt).days
                    if age_days > 14:
                        is_fresh = False
                        stale_snapshot_warning = f"Snapshot from {obs_date_str} is {age_days}d old; verify current stock/margin"
                except ValueError:
                    pass
            if margin_pct is None and sp.get("gross_margin_30d_ratio") is not None:
                margin_pct = float(sp["gross_margin_30d_ratio"]) * 100.0
            doc = sp.get("days_of_cover")
            if is_fresh and doc is not None and float(doc) < 10.0:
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
        if run_info:
            finish_run(rt_root, run_id=run_info["run_id"], status="error", exit_code=2, error_message=str(exc))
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
                "orders_unknown_partial": False,
                "source_campaigns": [r["source_campaign"]] if r.get("source_campaign") else [],
                "source_ad_groups": [r["source_ad_group"]] if r.get("source_ad_group") else [],
                "date_windows": [r["date_window"]] if r.get("date_window") else [],
            }
        else:
            duplicates_merged += 1
            cur_item = agg[t]
            # P1-10: Merging None orders with numeric 0 orders MUST NOT become certain zero orders!
            if has_orders_col:
                prev_o = cur_item["orders"]
                next_o = r.get("orders")
                if (prev_o is None and next_o is not None) or (prev_o is not None and next_o is None):
                    cur_item["orders_unknown_partial"] = True
            for k in ("clicks", "spend", "sales", "orders"):
                rv = r.get(k)
                if rv is not None:
                    cur_item[k] = (cur_item[k] or 0) + rv
            if r.get("source_campaign") and r["source_campaign"] not in cur_item["source_campaigns"]:
                cur_item["source_campaigns"].append(r["source_campaign"])
            if r.get("source_ad_group") and r["source_ad_group"] not in cur_item["source_ad_groups"]:
                cur_item["source_ad_groups"].append(r["source_ad_group"])
            if r.get("date_window") and r["date_window"] not in cur_item["date_windows"]:
                cur_item["date_windows"].append(r["date_window"])

    eligible_terms: list[dict] = []
    pending_review_terms: list[dict] = []
    excluded_terms: list[dict] = []
    skipped_existing: list[str] = []

    for t in order_seen:
        stat = dict(agg[t])
        if has_metrics:
            spend = stat["spend"]
            sales = stat["sales"]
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
            if stat.get("orders_unknown_partial"):
                alerts.append("orders_partially_unknown")
            if has_orders_col and stat["orders"] == 0 and not stat.get("orders_unknown_partial") and (stat["clicks"] or 0) >= args.bleeder_clicks:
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

    currency_out = sorted(currencies)[0] if len(currencies) == 1 else None
    batch_id = f"dec_{uuid.uuid4().hex[:10]}"
    build_info = get_active_build_info(rt_root)
    eligible_names = [x["term"] for x in eligible_terms]
    campaigns = []
    group_num = args.start_group
    for i in range(0, len(eligible_names), args.batch_size):
        batch = eligible_names[i : i + args.batch_size]
        for match_type, bid in [("BROAD", args.broad_bid), ("EXACT", args.exact_bid)]:
            aid = f"act_{uuid.uuid4().hex[:10]}"
            campaigns.append({
                "action_id": aid,
                "campaign_name": f"{args.sku_prefix}-{match_type}-{group_num}",
                "ad_group_name": f"{args.sku_prefix}-{match_type}-{group_num}",
                "match_type": match_type,
                "bidding_strategy": "FIXED_BIDS",
                "currency": currency_out,
                "daily_budget": args.budget,
                "top_of_search_modifier_pct": 0,
                "default_bid": bid,
                "keyword_count": len(batch),
                "keywords": batch,
            })
        group_num += 1

    proposal = {
        "status": "draft_pending_human_approval",
        "decision_batch_id": batch_id,
        "build_id": build_info["build_id"],
        "store": args.store,
        "site": args.site,
        "asin": args.asin,
        "product_id": args.product_id,
        "sku_prefix": args.sku_prefix,
        "currencies_seen": sorted(currencies),
        "has_metrics": has_metrics,
        "has_orders_col": has_orders_col,
        "acos_safety_line_pct": safety_line,
        "stockout_warning": stockout_warning,
        "stale_snapshot_warning": stale_snapshot_warning,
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

    if run_info:
        anom = []
        if any(any("orders_partially_unknown" in a for a in p["alerts"]) for p in pending_review_terms):
            anom.append("orders_partially_unknown")
        if stale_snapshot_warning:
            anom.append("stale_product_snapshot")
        finish_run(
            rt_root,
            run_id=run_info["run_id"],
            status="ok",
            exit_code=0,
            input_count=len(raw_recs),
            ok_count=len(eligible_terms),
            review_count=len(pending_review_terms),
            anomalies=anom,
        )
        proposal["task_id"] = run_info["task_id"]
        proposal["run_id"] = run_info["run_id"]

    print(json.dumps(proposal, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
