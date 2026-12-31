"""Minimal reproducible dirty-sample builder with allowlist columns and PII/entity redaction (C02, C22)."""

import re
from typing import Any

from kernel.tool_runtime import scrub_pii

# Columns that can safely keep raw values/structure for reproducing parsing/calc bugs
SAFE_HEADER_KEYWORDS = (
    "asin", "site", "站点", "国家", "currency", "币种",
    "周销", "weekly_sales", "前周销量", "prev_weekly_sales", "销量",
    "可用", "available", "待调仓", "pending_transfer", "fba", "fbm", "预留", "入库",
    "点击", "clicks", "花费", "spend", "销售额", "sales", "订单", "orders",
    "毛利", "margin", "标签", "label", "tag", "季节", "seasonal",
    "keyword", "搜索词", "search term",
)
# Columns whose values must be anonymized into deterministic tokens
SENSITIVE_HEADER_KEYWORDS = (
    "店", "store", "供应商", "supplier", "客户", "customer", "买家", "buyer",
    "姓名", "name", "电话", "phone", "手机", "邮箱", "email", "地址", "address",
    "银行", "bank", "账号", "account", "订单号", "order_id", "order id", "批注", "comment",
)


def _is_sensitive_header(h: str) -> bool:
    low = h.strip().lower()
    return any(k in low for k in SENSITIVE_HEADER_KEYWORDS)


def _is_safe_header(h: str) -> bool:
    low = h.strip().lower()
    return any(k in low for k in SAFE_HEADER_KEYWORDS)


def build_minimal_slice(
    headers: list[str],
    rows: list[Any],
    offending_indices: list[int],
    key_col_indices: list[int] | None = None,
    allowed_headers: set[str] | None = None,
) -> dict[str, Any]:
    """Construct a minimal reproducible slice: offending rows + same-key companion rows + 1 clean control row.

    Drops disallowed sensitive columns and replaces store/entity identifiers with deterministic tokens (STORE_1, ITEM_1).
    """
    n_rows = len(rows)
    if n_rows == 0:
        return {"headers": [str(h) for h in headers], "rows": [], "reason": "empty_input"}

    off_set = {i for i in offending_indices if 0 <= i < n_rows}
    selected: set[int] = set(off_set)

    # Pull companion rows sharing the same business key (e.g., duplicate ASIN inventory conflict!)
    if key_col_indices:
        off_keys = set()
        for i in off_set:
            r = rows[i]
            k = tuple(str(r[c] if c < len(r) else "").strip() for c in key_col_indices)
            if any(k):
                off_keys.add(k)
        for i, r in enumerate(rows):
            if i in selected:
                continue
            k = tuple(str(r[c] if c < len(r) else "").strip() for c in key_col_indices)
            if k in off_keys:
                selected.add(i)
                if len(selected) >= 8:
                    break

    # Include 1 clean control row for side-by-side comparison
    for i in range(n_rows):
        if i not in selected:
            selected.add(i)
            break

    keep_indices = sorted(selected)[:10]

    # Column allowlist
    keep_cols: list[tuple[int, str, bool]] = []
    for idx, h in enumerate(headers):
        hs = str(h or f"col_{idx}").strip()
        if allowed_headers is not None and hs not in allowed_headers:
            continue
        if _is_sensitive_header(hs):
            keep_cols.append((idx, hs, True))
        elif allowed_headers is not None or _is_safe_header(hs):
            keep_cols.append((idx, hs, False))
        else:
            # Drop unknown columns that might carry private notes/comments
            continue

    token_maps: dict[int, dict[str, str]] = {}
    out_rows = []
    for ridx in keep_indices:
        raw_r = rows[ridx]
        rec: dict[str, Any] = {"_is_offending": ridx in off_set}
        for cidx, col_name, redact_token in keep_cols:
            val = raw_r[cidx] if cidx < len(raw_r) else None
            if redact_token and val is not None and str(val).strip() != "":
                sval = str(val).strip()
                tmap = token_maps.setdefault(cidx, {})
                if sval not in tmap:
                    prefix = "STORE" if ("店" in col_name or "store" in col_name.lower()) else "REDACTED"
                    tmap[sval] = f"{prefix}_{len(tmap) + 1}"
                rec[col_name] = tmap[sval]
            else:
                rec[col_name] = scrub_pii(val)
        out_rows.append(rec)

    return {
        "headers": [name for _, name, _ in keep_cols],
        "offending_count": len(off_set),
        "total_input_rows": n_rows,
        "rows": out_rows,
    }


def sanitize_record(row_dict: dict[str, Any], allowed_fields: set[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row_dict.items():
        if allowed_fields is not None and k not in allowed_fields:
            continue
        if _is_sensitive_header(str(k)):
            out[k] = "[REDACTED]"
        else:
            out[k] = scrub_pii(v)
    return out
