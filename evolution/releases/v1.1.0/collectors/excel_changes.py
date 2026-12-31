"""Read-only 3-layer semantic Excel diff & authorized-directory artifact tracker (C13-C16).

Safety guarantees:
- NEVER modifies, locks, or deletes any human-edited workbook (strictly read-only).
- Reordering rows or columns produces ZERO false business diffs (C14).
- Zero-change files emit ONLY 'artifact_unchanged_observed', NEVER 'golden_positive' (C16).
"""

import json
import re
from pathlib import Path
from typing import Any
from openpyxl import load_workbook

from kernel.memory_store import MemoryStore
from kernel.tool_runtime import (
    _connect,
    _now_iso,
    _sha256_file,
    record_capture_health,
    scrub_pii,
)

KEY_COL_CANDIDATES = [
    ("store", "site", "asin"),
    ("店铺", "站点", "ASIN"),
    ("site", "asin"),
    ("站点", "ASIN"),
    ("asin",),
    ("ASIN",),
    ("product_id",),
    ("sku",),
    ("SKU",),
    ("关键词",),
    ("客户搜索词",),
]


def _norm_header(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip())


def _norm_cell_val(val: Any) -> Any:
    """Normalize WPS/Excel incidental formatting (e.g. 10.0 vs 10, surrounding whitespace)."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, float):
        if val.is_integer():
            return int(val)
        return round(val, 6)
    if isinstance(val, str):
        s = val.strip()
        if s == "":
            return None
        return s
    return val


def _detect_key_columns(headers: list[str], override: list[str] | None = None) -> list[str]:
    if override:
        return [c for c in override if c in headers]
    low_map = {h.lower(): h for h in headers if h}
    for cand in KEY_COL_CANDIDATES:
        matched = [low_map[c.lower()] for c in cand if c.lower() in low_map]
        if len(matched) == len(cand):
            return matched
    return [headers[0]] if headers and headers[0] else []


def _read_sheet_table(ws) -> tuple[list[str], dict[str, dict[str, Any]], int]:
    all_rows = list(ws.iter_rows(values_only=True))
    if not all_rows:
        return [], {}, 0
    raw_headers = [_norm_header(h) for h in all_rows[0]]
    headers = [h for h in raw_headers if h]
    header_indices = [(i, h) for i, h in enumerate(raw_headers) if h]
    key_cols = _detect_key_columns(headers)

    row_map: dict[str, dict[str, Any]] = {}
    dup_counter: dict[str, int] = {}
    non_empty_rows = 0
    for r in all_rows[1:]:
        if not r or not any(v is not None and str(v).strip() != "" for v in r):
            continue
        non_empty_rows += 1
        rec = {h: _norm_cell_val(r[i] if i < len(r) else None) for i, h in header_indices}
        if key_cols:
            base_key = " | ".join(str(rec.get(k) or "") for k in key_cols)
        else:
            base_key = f"row_{non_empty_rows}"
        cnt = dup_counter.get(base_key, 0) + 1
        dup_counter[base_key] = cnt
        row_key = base_key if cnt == 1 else f"{base_key}#{cnt}"
        row_map[row_key] = rec
    return headers, row_map, non_empty_rows


def compare_workbooks_semantic(
    draft_path: Path,
    current_path: Path,
    key_columns: list[str] | None = None,
) -> dict[str, Any]:
    """Read-only 3-layer semantic diff: file_level, structure_level, business_level."""
    if not current_path.exists():
        return {"file_level": {"status": "missing"}, "structure_level": {}, "business_diffs": []}

    draft_hash = _sha256_file(draft_path)
    curr_hash = _sha256_file(current_path)
    if draft_hash and curr_hash and draft_hash == curr_hash:
        return {
            "file_level": {"status": "unchanged", "byte_identical": True, "format_changed": False},
            "structure_level": {"sheet_changes": [], "column_changes": []},
            "business_diffs": [],
        }

    try:
        wb_old = load_workbook(draft_path, data_only=True, read_only=True)
        wb_new = load_workbook(current_path, data_only=True, read_only=True)
    except Exception as exc:
        return {
            "file_level": {"status": "unreadable_locked", "error": str(exc)},
            "structure_level": {},
            "business_diffs": [],
        }

    try:
        old_sheets = list(wb_old.sheetnames)
        new_sheets = list(wb_new.sheetnames)
        added_sheets = [s for s in new_sheets if s not in old_sheets]
        removed_sheets = [s for s in old_sheets if s not in new_sheets]
        common_sheets = [s for s in old_sheets if s in new_sheets]

        col_changes = []
        business_diffs = []
        row_delta = {}

        for sname in common_sheets:
            h_old, r_old, n_old = _read_sheet_table(wb_old[sname])
            h_new, r_new, n_new = _read_sheet_table(wb_new[sname])
            row_delta[sname] = n_new - n_old

            set_old, set_new = set(h_old), set(h_new)
            added_cols = sorted(set_new - set_old)
            removed_cols = sorted(set_old - set_new)
            if added_cols or removed_cols:
                col_changes.append({"sheet": sname, "added": added_cols, "removed": removed_cols})

            common_cols = sorted(set_old & set_new)
            # Re-key if custom key_columns given
            if key_columns:
                r_old_k = {" | ".join(str(v.get(k) or "") for k in key_columns): v for v in r_old.values()}
                r_new_k = {" | ".join(str(v.get(k) or "") for k in key_columns): v for v in r_new.values()}
            else:
                r_old_k, r_new_k = r_old, r_new

            for rk in sorted(set(r_old_k.keys()) | set(r_new_k.keys())):
                if rk not in r_new_k:
                    business_diffs.append({"sheet": sname, "entity_key": rk, "field": "__ROW__", "before": "present", "after": "removed"})
                    continue
                if rk not in r_old_k:
                    business_diffs.append({"sheet": sname, "entity_key": rk, "field": "__ROW__", "before": "absent", "after": "added"})
                    continue
                rec_old, rec_new = r_old_k[rk], r_new_k[rk]
                for col in common_cols:
                    v_old = rec_old.get(col)
                    v_new = rec_new.get(col)
                    if v_old != v_new:
                        business_diffs.append({
                            "sheet": sname,
                            "entity_key": rk,
                            "field": col,
                            "before": scrub_pii(v_old),
                            "after": scrub_pii(v_new),
                        })

        has_struct = bool(added_sheets or removed_sheets or col_changes)
        status = "modified" if (business_diffs or has_struct) else "unchanged"
        return {
            "file_level": {
                "status": status,
                "byte_identical": False,
                "format_changed": draft_path.suffix.lower() != current_path.suffix.lower(),
            },
            "structure_level": {
                "added_sheets": added_sheets,
                "removed_sheets": removed_sheets,
                "column_changes": col_changes,
                "row_count_delta": row_delta,
            },
            "business_diffs": business_diffs,
        }
    finally:
        wb_old.close()
        wb_new.close()


def _extract_signature(xlsx_path: Path) -> tuple[set[str], set[str]]:
    """Return (headers_set, keys_set) from first sheet for Save-As matching (C15)."""
    try:
        wb = load_workbook(xlsx_path, data_only=True, read_only=True)
        try:
            ws = wb[wb.sheetnames[0]]
            headers, row_map, _ = _read_sheet_table(ws)
            return set(headers), set(row_map.keys())
        finally:
            wb.close()
    except Exception:
        return set(), set()


def _find_save_as_match(
    artifact_row: Any,
    candidate_files: list[Path],
    sig_cache: dict[Path, tuple[set[str], set[str]]],
) -> tuple[Path | None, str]:
    aid = artifact_row["artifact_id"]
    orig = Path(artifact_row["original_path"])

    # Priority 1: explicit artifact_id in filename
    for cf in candidate_files:
        if aid in cf.name:
            return cf, "artifact_id_in_name"

    # Priority 2: registered original path still exists
    if orig.exists():
        return orig, "registered_path"

    # Priority 3: high-confidence header + key overlap (>= 0.7) inside authorized workspace dirs
    snap = Path(artifact_row["snapshot_path"])
    if not snap.exists():
        return None, "snapshot_missing"
    if snap not in sig_cache:
        sig_cache[snap] = _extract_signature(snap)
    s_headers, s_keys = sig_cache[snap]
    if not s_headers or not s_keys:
        return None, "unmatched"

    best_file: Path | None = None
    best_score = 0.0
    for cf in candidate_files:
        if cf.name.startswith("~$"):
            continue
        if cf not in sig_cache:
            sig_cache[cf] = _extract_signature(cf)
        c_headers, c_keys = sig_cache[cf]
        if not c_headers or not c_keys:
            continue
        h_overlap = len(s_headers & c_headers) / max(len(s_headers), 1)
        k_overlap = len(s_keys & c_keys) / max(len(s_keys), 1)
        score = 0.5 * h_overlap + 0.5 * k_overlap
        if score >= 0.7 and score > best_score:
            best_score = score
            best_file = cf

    if best_file is not None:
        return best_file, f"signature_match:{best_score:.2f}"
    return None, "unmatched"


def scan_authorized_artifacts(
    root: Path,
    extra_dirs: list[Path] | None = None,
    *,
    emit_shared_events: bool = True,
) -> dict[str, Any]:
    """Scan registered deliverables strictly inside authorized dirs and record L0 semantic diffs."""
    r = root.resolve()
    search_dirs = [r / "outputs", r / "outputs" / "final"]
    if extra_dirs:
        search_dirs.extend(extra_dirs)

    candidate_files: list[Path] = []
    for d in search_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for p in sorted(d.glob("*.xlsx")) + sorted(d.glob("*.xlsm")):
            if p.name.startswith("~$"):
                continue
            candidate_files.append(p.resolve())
    candidate_files = list(dict.fromkeys(candidate_files))

    sig_cache: dict[Path, tuple[set[str], set[str]]] = {}
    store = MemoryStore(r)
    checked = 0
    modified_cnt = 0
    unchanged_cnt = 0
    unmatched_cnt = 0
    results = []

    with _connect(r) as conn:
        arts = conn.execute("SELECT * FROM artifacts ORDER BY created_at ASC").fetchall()

    for art in arts:
        checked += 1
        snap = Path(art["snapshot_path"])
        matched_path, match_method = _find_save_as_match(art, candidate_files, sig_cache)
        now = _now_iso()

        if matched_path is None:
            unmatched_cnt += 1
            with _connect(r) as conn:
                conn.execute("UPDATE artifacts SET last_status = 'unmatched', updated_at = ? WHERE artifact_id = ?", (now, art["artifact_id"]))
            results.append({"artifact_id": art["artifact_id"], "status": "unmatched", "reason": match_method})
            continue

        diff = compare_workbooks_semantic(snap, matched_path)
        f_status = diff["file_level"]["status"]
        if f_status == "unreadable_locked":
            results.append({"artifact_id": art["artifact_id"], "status": "unreadable_locked", "path": str(matched_path)})
            continue

        if f_status == "unchanged":
            unchanged_cnt += 1
            new_st = "unchanged"
            with _connect(r) as conn:
                conn.execute("UPDATE artifacts SET last_status = ?, updated_at = ? WHERE artifact_id = ?", (new_st, now, art["artifact_id"]))
            # C16: Unchanged files are ONLY 'artifact_unchanged_observed', NEVER 'golden_positive'!
            if emit_shared_events:
                store.record_observation(
                    observation_type="artifact_unchanged_observed",
                    workflow_id=art["workflow_id"],
                    evidence_level="L0_observed",
                    task_id=art["task_id"],
                    run_id=art["run_id"],
                    artifact_id=art["artifact_id"],
                    summary=f"Delivered artifact unchanged ({match_method}); not assumed golden_positive.",
                    details={"match_method": match_method, "byte_identical": diff["file_level"].get("byte_identical")},
                    actor_source="collector",
                )
            results.append({"artifact_id": art["artifact_id"], "status": "unchanged", "match_method": match_method})
        else:
            modified_cnt += 1
            new_st = "matched_save_as" if match_method != "registered_path" else "modified"
            with _connect(r) as conn:
                conn.execute("UPDATE artifacts SET last_status = ?, updated_at = ? WHERE artifact_id = ?", (new_st, now, art["artifact_id"]))
            bdiffs = diff["business_diffs"][:50]
            if emit_shared_events:
                store.record_observation(
                    observation_type="artifact_change_observed",
                    workflow_id=art["workflow_id"],
                    evidence_level="L0_observed",
                    task_id=art["task_id"],
                    run_id=art["run_id"],
                    artifact_id=art["artifact_id"],
                    summary=f"Human edit detected: {len(diff['business_diffs'])} business diff(s) ({match_method})",
                    details=scrub_pii({
                        "match_method": match_method,
                        "total_business_diffs": len(diff["business_diffs"]),
                        "structure_level": diff["structure_level"],
                        "sample_diffs": bdiffs,
                    }),
                    actor_source="collector",
                )
            results.append({
                "artifact_id": art["artifact_id"],
                "status": new_st,
                "match_method": match_method,
                "business_diff_count": len(diff["business_diffs"]),
            })

    summary = {
        "checked": checked,
        "modified": modified_cnt,
        "unchanged": unchanged_cnt,
        "unmatched": unmatched_cnt,
        "results": results,
    }
    record_capture_health(r, "excel_changes", "ok", {"checked": checked, "modified": modified_cnt, "unmatched": unmatched_cnt})
    return summary
