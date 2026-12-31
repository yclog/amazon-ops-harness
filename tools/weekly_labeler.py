#!/usr/bin/env python3
"""Deterministic weekly ASIN labeler (B1-B4) with EU/UK locale decimals, blank/special tag guards & runtime capture."""

import argparse
import csv
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.release_gate import verify_protected_intact
from kernel.tool_runtime import begin_run, finish_run

SPECIAL_PRESERVE_KEYWORDS = ("铺货-B4", "B4", "新品", "节日", "已下架", "清仓")


def _parse_locale_float(raw: str) -> float:
    """Parse UK ('1,234.56') and EU ('10,0', '1.234,56') numeric strings accurately (P1-09)."""
    s = raw.replace("\u00a0", "").replace(" ", "").strip()
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    return float(s)


def _parse_ratio(val) -> float | None:
    """Parse gross margin preserving raw precision. Accepts '15%', '10,0%', or '0.15'/'0,15'."""
    if val is None:
        return None
    raw = str(val).strip()
    if raw in ("", "-", "--", "None", "null"):
        return None
    if raw.endswith("%"):
        return _parse_locale_float(raw[:-1]) / 100.0
    return _parse_locale_float(raw)


def _parse_int(val) -> int | None:
    if val is None:
        return None
    raw = str(val).strip()
    if raw in ("", "-", "--", "None", "null"):
        return None
    return int(round(_parse_locale_float(raw)))


def _load_table(path: Path, sheet: str | None = None) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    if suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        ws = wb[sheet or wb.sheetnames[0]]
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return []
        headers = [str(c or "").strip() for c in all_rows[0]]
        return [dict(zip(headers, r)) for r in all_rows[1:] if any(x is not None for x in r)]
    raise ValueError(f"Unsupported format: {suffix}")


def _pick(row: dict, keys: list[str]):
    for k in keys:
        if k in row:
            return row[k]
    return None


def classify_row(row7: dict, row30: dict | None) -> dict:
    store = str(_pick(row7, ["store", "店铺"]) or "DEFAULT").strip()
    site = str(_pick(row7, ["site", "站点", "国家"]) or "DEFAULT").strip().upper()
    asin = str(_pick(row7, ["asin", "ASIN"]) or "").strip()
    orig_label_raw = _pick(row7, ["orig_label", "原标签", "Listing标签", "标签"])
    orig_label = "" if orig_label_raw is None else str(orig_label_raw).strip()

    sales7 = _parse_int(_pick(row7, ["sales_7d", "周销", "近7天销量", "销量"]))
    margin7 = _parse_ratio(_pick(row7, ["margin_7d", "近7天利润", "毛利率", "7天毛利率"]))
    margin30 = _parse_ratio(_pick(row30, ["margin_30d", "近30天利润", "毛利率", "30天毛利率"])) if row30 else None

    result = {
        "store": store,
        "site": site,
        "asin": asin,
        "orig_label": orig_label,
        "sales_7d": sales7,
        "margin_7d_ratio": margin7,
        "margin_30d_ratio": margin30,
        "new_label": None,
        "needs_review": False,
        "reason": "",
    }

    if orig_label == "":
        result["needs_review"] = True
        result["reason"] = "blank_original_label_requires_review(G16)"
        return result

    if any(k in orig_label for k in SPECIAL_PRESERVE_KEYWORDS):
        result["new_label"] = orig_label
        result["reason"] = "special_label_preserved"
        return result

    if sales7 is None or margin7 is None:
        result["needs_review"] = True
        result["reason"] = "missing_7d_sales_or_margin"
        return result

    if margin7 > 0:
        if sales7 <= 0:
            result["needs_review"] = True
            result["reason"] = "positive_margin_with_non_positive_sales"
        elif (sales7 >= 5 and margin7 >= 0.20) or (sales7 > 20 and 0.10 < margin7 < 0.20):
            result["new_label"] = "铺货-B1"
            result["reason"] = "positive_high_volume_or_margin_b1"
        else:
            result["new_label"] = "铺货-B2"
            result["reason"] = "positive_standard_b2"
        return result

    if margin7 == 0 and sales7 > 0:
        result["needs_review"] = True
        result["reason"] = "sales_positive_with_zero_margin(G18)"
        return result

    if margin30 is None:
        result["needs_review"] = True
        result["reason"] = "requires_30d_margin_missing"
    elif margin30 < 0:
        result["new_label"] = "铺货-B3"
        result["reason"] = "30d_margin_negative_b3"
    elif margin30 > 0:
        result["new_label"] = "铺货-B2"
        result["reason"] = "30d_margin_positive_b2"
    else:
        result["needs_review"] = True
        result["reason"] = "30d_margin_exactly_zero(G18)"
    return result


def label_tables(rows7: list[dict], rows30: list[dict] | None = None) -> dict:
    seen7 = set()
    map30: dict[tuple[str, str, str], dict] = {}
    if rows30:
        for r in rows30:
            k = (
                str(_pick(r, ["store", "店铺"]) or "DEFAULT").strip(),
                str(_pick(r, ["site", "站点", "国家"]) or "DEFAULT").strip().upper(),
                str(_pick(r, ["asin", "ASIN"]) or "").strip(),
            )
            if k in map30:
                raise ValueError(f"Duplicate primary key in 30d table: {k}")
            map30[k] = r

    items = []
    review_count = 0
    for r in rows7:
        k = (
            str(_pick(r, ["store", "店铺"]) or "DEFAULT").strip(),
            str(_pick(r, ["site", "站点", "国家"]) or "DEFAULT").strip().upper(),
            str(_pick(r, ["asin", "ASIN"]) or "").strip(),
        )
        if k in seen7:
            raise ValueError(f"Duplicate primary key in 7d table: {k}")
        seen7.add(k)
        res = classify_row(r, map30.get(k))
        if res["needs_review"]:
            review_count += 1
        items.append(res)

    return {
        "total_items": len(items),
        "review_count": review_count,
        "items": items,
    }


def main():
    parser = argparse.ArgumentParser(description="Deterministic weekly ASIN labeler (B1-B4).")
    parser.add_argument("--no-boot-check", action="store_true")
    parser.add_argument("--no-runtime", action="store_true")
    parser.add_argument("--runtime-root", default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--input-7d", required=True)
    parser.add_argument("--input-30d", default=None)
    args = parser.parse_args()

    if not args.no_boot_check:
        ok, issues = verify_protected_intact()
        if not ok:
            print(json.dumps({"error": "protected_kernel_tampered", "issues": issues}, ensure_ascii=False))
            sys.exit(1)

    in7 = Path(args.input_7d)
    rt_root = Path(args.runtime_root).resolve() if args.runtime_root else None
    run_info = None
    if not args.no_runtime:
        run_info = begin_run(rt_root, workflow_id="weekly_label", tool_name="weekly_labeler.py", task_id=args.task_id, input_path=in7)

    try:
        r7 = _load_table(in7)
        r30 = _load_table(Path(args.input_30d)) if args.input_30d else None
        out = label_tables(r7, r30)
    except Exception as exc:
        if run_info:
            finish_run(rt_root, run_id=run_info["run_id"], status="error", exit_code=2, error_message=str(exc))
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(2)

    if run_info:
        anomalies = sorted({it["reason"] for it in out["items"] if it["needs_review"]})
        finish_run(
            rt_root,
            run_id=run_info["run_id"],
            status="ok",
            exit_code=0,
            input_count=out["total_items"],
            ok_count=out["total_items"] - out["review_count"],
            review_count=out["review_count"],
            anomalies=anomalies,
        )
        out["task_id"] = run_info["task_id"]
        out["run_id"] = run_info["run_id"]

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
