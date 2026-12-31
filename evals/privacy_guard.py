"""Dual-assertion privacy scanner and S01-S10 sanitization invariant verifier."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

ALLOWED_SYNTHETIC_ASIN_RE = re.compile(r"^B0(?:DEV|BLD|VAR)\d{5}$")
RAW_ASIN_RE = re.compile(r"\bB0[A-Z0-9]{8}\b")
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.IGNORECASE)
WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\s\"'<>|]+", re.IGNORECASE)
MAC_USER_PATH_RE = re.compile(r"/Users/shannan[^\s\"'<>|]*")
TOKEN_SPLIT_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
WORD_RE = re.compile(r"[A-Za-z0-9_.\u4e00-\u9fff-]+")


def salted_hash(token: str, salt: str) -> str:
    normalized = token.strip().casefold()
    return hashlib.sha256(f"{salt}:{normalized}".encode("utf-8")).hexdigest()


def load_blocklist(path: Path | None) -> tuple[str, set[str], set[str]]:
    if not path or not path.exists():
        return "", set(), set()
    data = json.loads(path.read_text(encoding="utf-8"))
    salt = str(data.get("salt", ""))
    exact_hashes = set(data.get("exact_hashes", []))
    phrase_hashes = set(data.get("phrase_hashes", []))
    return salt, exact_hashes, phrase_hashes


OOXML_NS_PREFIXES = (
    "http://schemas.openxmlformats.org/",
    "http://schemas.microsoft.com/",
    "http://purl.org/dc/",
    "http://www.w3.org/",
    "url://redacted.invalid/",
)


def _iter_text_findings(
    text: str,
    location: str,
    salt: str,
    exact_hashes: set[str],
    phrase_hashes: set[str],
    allow_synthetic_asins: bool = True,
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if not text:
        return findings

    for m in RAW_ASIN_RE.finditer(text):
        tok = m.group(0)
        if allow_synthetic_asins and ALLOWED_SYNTHETIC_ASIN_RE.fullmatch(tok):
            continue
        findings.append({"location": location, "kind": "raw_asin", "preview": tok[:4] + "******"})

    for m in PHONE_RE.finditer(text):
        findings.append({"location": location, "kind": "phone", "preview": "<redacted_phone>"})

    for m in EMAIL_RE.finditer(text):
        val = m.group(0)
        if val.endswith(".invalid") or val.endswith("@example.com"):
            continue
        findings.append({"location": location, "kind": "email", "preview": "<redacted_email>"})

    for m in URL_RE.finditer(text):
        val = m.group(0)
        if "example.invalid" in val or "example.com" in val:
            continue
        if any(val.startswith(prefix) for prefix in OOXML_NS_PREFIXES):
            continue
        findings.append({"location": location, "kind": "url", "preview": "<redacted_url>"})

    if WIN_USER_PATH_RE.search(text):
        findings.append({"location": location, "kind": "windows_user_path", "preview": "<redacted_path>"})

    if MAC_USER_PATH_RE.search(text):
        findings.append({"location": location, "kind": "mac_user_path", "preview": "<redacted_path>"})

    if salt and exact_hashes:
        for tok in WORD_RE.findall(text):
            if len(tok) < 2:
                continue
            if salted_hash(tok, salt) in exact_hashes:
                findings.append({"location": location, "kind": "hashed_token", "preview": "<redacted_token>"})
            elif "-" in tok or "." in tok:
                for sub in tok.replace(".", "-").split("-"):
                    if len(sub) >= 2 and salted_hash(sub, salt) in exact_hashes:
                        findings.append({"location": location, "kind": "hashed_token", "preview": "<redacted_token>"})
                        break

    if salt and phrase_hashes:
        # Check exact normalized cell/line value against phrase hashes (store names, multi-word MSKUs, person names)
        whole = text.strip().casefold()
        if whole and salted_hash(whole, salt) in phrase_hashes:
            findings.append({"location": location, "kind": "hashed_phrase", "preview": "<redacted_phrase>"})
        for chunk in re.split(r"[,;\n\r\t\"'|]+", text):
            c = chunk.strip().casefold()
            if len(c) >= 2 and salted_hash(c, salt) in phrase_hashes:
                findings.append({"location": location, "kind": "hashed_phrase", "preview": "<redacted_phrase>"})

    return findings


def scan_xlsx(
    path: Path,
    salt: str,
    exact_hashes: set[str],
    phrase_hashes: set[str],
    allow_synthetic_asins: bool = True,
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    # Zip XML inspection for externalLinks / hidden usernames / comments / properties
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for name in zf.namelist():
                low = name.lower()
                if "externallinks/" in low:
                    findings.append({"location": f"{path.name}::{name}", "kind": "external_link_xml", "preview": name})
                if low.startswith("docprops/") or "comments" in low or "_rels/" in low:
                    raw = zf.read(name).decode("utf-8", errors="ignore")
                    findings.extend(
                        _iter_text_findings(
                            raw, f"{path.name}::{name}", salt, exact_hashes, phrase_hashes, allow_synthetic_asins
                        )
                    )
    except zipfile.BadZipFile:
        findings.append({"location": str(path), "kind": "bad_xlsx_zip", "preview": path.name})
        return findings

    wb = load_workbook(path, data_only=False, read_only=False)
    try:
        props = wb.properties
        for prop_name in ("creator", "lastModifiedBy", "title", "subject", "description", "keywords"):
            val = getattr(props, prop_name, None)
            if val:
                findings.extend(
                    _iter_text_findings(
                        str(val), f"{path.name}::prop.{prop_name}", salt, exact_hashes, phrase_hashes, allow_synthetic_asins
                    )
                )
        for ws in wb.worksheets:
            findings.extend(
                _iter_text_findings(
                    ws.title, f"{path.name}::sheet_name", salt, exact_hashes, phrase_hashes, allow_synthetic_asins
                )
            )
            for row in ws.iter_rows():
                for cell in row:
                    val = cell.value
                    if val is not None:
                        findings.extend(
                            _iter_text_findings(
                                str(val),
                                f"{path.name}::{ws.title}!{cell.coordinate}",
                                salt,
                                exact_hashes,
                                phrase_hashes,
                                allow_synthetic_asins,
                            )
                        )
                    if cell.comment and cell.comment.text:
                        findings.extend(
                            _iter_text_findings(
                                cell.comment.text,
                                f"{path.name}::{ws.title}!{cell.coordinate}.comment",
                                salt,
                                exact_hashes,
                                phrase_hashes,
                                allow_synthetic_asins,
                            )
                        )
                    if cell.hyperlink and cell.hyperlink.target:
                        findings.extend(
                            _iter_text_findings(
                                cell.hyperlink.target,
                                f"{path.name}::{ws.title}!{cell.coordinate}.hyperlink",
                                salt,
                                exact_hashes,
                                phrase_hashes,
                                allow_synthetic_asins,
                            )
                        )
    finally:
        wb.close()
    return findings


def scan_file(
    path: Path,
    salt: str,
    exact_hashes: set[str],
    phrase_hashes: set[str],
    allow_synthetic_asins: bool = True,
) -> list[dict[str, str]]:
    if path.name == "sensitive_token_hashes.json":
        return []
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return scan_xlsx(path, salt, exact_hashes, phrase_hashes, allow_synthetic_asins)
    if suffix in (".csv", ".json", ".jsonl", ".md", ".txt", ".py", ".yaml", ".yml"):
        text = path.read_text(encoding="utf-8", errors="replace")
        return _iter_text_findings(text, path.name, salt, exact_hashes, phrase_hashes, allow_synthetic_asins)
    return []


def scan_paths(
    paths: list[Path],
    blocklist_path: Path | None,
    allow_synthetic_asins: bool = True,
) -> dict[str, Any]:
    salt, exact_hashes, phrase_hashes = load_blocklist(blocklist_path)
    all_findings: list[dict[str, str]] = []
    scanned_files = 0
    for target in paths:
        if not target.exists():
            continue
        files = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file())
        for f in files:
            if "__pycache__" in f.parts or f.name.startswith("."):
                continue
            scanned_files += 1
            for item in scan_file(f, salt, exact_hashes, phrase_hashes, allow_synthetic_asins):
                item["file"] = str(f)
                all_findings.append(item)
    return {
        "scanned_files": scanned_files,
        "residual_sensitive_count": len(all_findings),
        "findings": all_findings,
    }


def run_canary_self_test(blocklist_path: Path | None) -> dict[str, Any]:
    """Dual assertion: planted sensitive items MUST be caught 100%, benign prose MUST have 0 false positives."""
    salt, exact_hashes, phrase_hashes = load_blocklist(blocklist_path)
    canary_cases = [
        ("phone", "联系电话 13800138000", "phone"),
        ("email", "ops.team@gmail.com", "email"),
        ("raw_asin", "检查 ASIN B0H9LHCD9M 的库存", "raw_asin"),
        ("win_path", r"C:\Users\alice\Desktop\report.xlsx", "windows_user_path"),
        ("mac_path", "/Users/shannan/Downloads/secret.xlsx", "mac_user_path"),
        ("url", "https://www.amazon.co.uk/dp/EXAMPLE", "url"),
    ]
    caught = 0
    missed: list[str] = []
    for name, payload, expected_kind in canary_cases:
        res = _iter_text_findings(payload, name, salt, exact_hashes, phrase_hashes, allow_synthetic_asins=True)
        if any(x["kind"] == expected_kind for x in res):
            caught += 1
        else:
            missed.append(name)

    # XLSX author metadata canary
    with tempfile.TemporaryDirectory() as tmp:
        wb_path = Path(tmp) / "canary.xlsx"
        wb = Workbook()
        wb.properties.creator = "ops@company-real.com"
        wb.active["A1"] = "ok"
        wb.save(wb_path)
        xlsx_res = scan_xlsx(wb_path, salt, exact_hashes, phrase_hashes, allow_synthetic_asins=True)
        if any(x["kind"] == "email" for x in xlsx_res):
            caught += 1
        else:
            missed.append("xlsx_author_metadata")
    total_canaries = len(canary_cases) + 1

    benign_cases = [
        "B0DEV00001 铺货-B1 近7天销量 12 毛利率 15.5%",
        "VoltJourney Store-UK 建议先按 8 周覆盖试算，待人工确认",
        "contact local@example.invalid for synthetic fixture tests",
        "标题长度 90 字符，长描述 1295 字符，搜索词 249 字节",
    ]
    false_positives: list[dict[str, str]] = []
    for idx, text in enumerate(benign_cases):
        res = _iter_text_findings(text, f"benign_{idx}", salt, exact_hashes, phrase_hashes, allow_synthetic_asins=True)
        false_positives.extend(res)

    return {
        "canary_total": total_canaries,
        "canary_caught": caught,
        "canary_recall": caught / total_canaries if total_canaries else 0.0,
        "canary_missed": missed,
        "benign_false_positive": len(false_positives),
        "false_positives": false_positives,
    }


def verify_cross_table_mapping(
    before_tables: dict[str, list[str]],
    after_tables: dict[str, list[str]],
) -> tuple[bool, str]:
    """S01 invariant: pairwise equality across ALL tables must be identical before and after sanitization."""
    if set(before_tables.keys()) != set(after_tables.keys()):
        return False, "table_keys_mismatch"
    before_flat: list[tuple[str, int, str]] = []
    after_flat: list[tuple[str, int, str]] = []
    for name in sorted(before_tables.keys()):
        b_vals, a_vals = before_tables[name], after_tables[name]
        if len(b_vals) != len(a_vals):
            return False, f"row_count_mismatch:{name}"
        for i, (bv, av) in enumerate(zip(b_vals, a_vals)):
            before_flat.append((name, i, str(bv)))
            after_flat.append((name, i, str(av)))
    for i in range(len(before_flat)):
        for j in range(i + 1, len(before_flat)):
            if (before_flat[i][2] == before_flat[j][2]) != (after_flat[i][2] == after_flat[j][2]):
                return (
                    False,
                    f"equivalence_broken:({before_flat[i][0]}[{before_flat[i][1]}],{before_flat[j][0]}[{before_flat[j][1]}])",
                )
    return True, "ok"


def verify_text_lengths(before_str: str, after_str: str) -> tuple[bool, str]:
    """S03 invariant: preserve exact character count and UTF-8 byte length."""
    bc, ac = len(before_str), len(after_str)
    bb, ab = len(before_str.encode("utf-8")), len(after_str.encode("utf-8"))
    if bc != ac or bb != ab:
        return False, f"length_mismatch:chars({bc}!={ac}),bytes({bb}!={ab})"
    return True, "ok"


def verify_numeric_precision(before_val: Any, after_val: Any) -> tuple[bool, str]:
    """S04/S07 invariant: preserve raw floats, Decimal precision, zero vs None, error tokens, formulas."""
    if type(before_val) is not type(after_val):
        if isinstance(before_val, Decimal) and isinstance(after_val, Decimal):
            pass
        else:
            return False, f"type_mismatch:{type(before_val).__name__}!={type(after_val).__name__}"
    if isinstance(before_val, float):
        if repr(before_val) != repr(after_val):
            return False, f"float_precision_lost:{repr(before_val)}!={repr(after_val)}"
        return True, "ok"
    if before_val != after_val:
        return False, f"value_mismatch:{before_val!r}!={after_val!r}"
    return True, "ok"


def verify_suites_invariants(suite_dirs: list[Path]) -> tuple[bool, list[str]]:
    """Validate structural S01-S10 metadata invariants recorded in each suite's manifest.json."""
    errors: list[str] = []
    for sdir in suite_dirs:
        manifest_path = sdir / "manifest.json"
        if not manifest_path.exists():
            errors.append(f"missing_manifest:{sdir}")
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        cases = manifest.get("cases", {})
        if not cases:
            errors.append(f"empty_cases:{sdir}")
        for case_id, meta in cases.items():
            for inv_name, inv_ok in meta.get("sanitization_checks", {}).items():
                if not inv_ok:
                    errors.append(f"{sdir.name}/{case_id}:{inv_name}=false")
            for rel in meta.get("files", []):
                p = sdir / rel
                if not p.exists():
                    errors.append(f"missing_fixture:{sdir.name}/{rel}")
    return len(errors) == 0, errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Privacy & Sanitization Invariant Verifier")
    parser.add_argument("--verify-suites", nargs="+", help="Golden suite directories to verify")
    parser.add_argument("--blocklist", help="Path to sensitive_token_hashes.json")
    parser.add_argument("--strict-raw-asin", action="store_true", help="Flag synthetic ASINs too")
    args = parser.parse_args()

    targets = [Path(p).resolve() for p in (args.verify_suites or [])]
    blocklist = Path(args.blocklist).resolve() if args.blocklist else None
    if blocklist is None:
        for t in targets:
            candidate = t / "sensitive_token_hashes.json"
            if candidate.exists():
                blocklist = candidate
                break

    scan_res = scan_paths(targets, blocklist, allow_synthetic_asins=not args.strict_raw_asin)
    canary_res = run_canary_self_test(blocklist)
    inv_ok, inv_errors = verify_suites_invariants(targets)

    report = {
        "scanned_files": scan_res["scanned_files"],
        "residual_sensitive_count": scan_res["residual_sensitive_count"],
        "findings": scan_res["findings"][:50],
        "canary_recall": canary_res["canary_recall"],
        "canary_missed": canary_res["canary_missed"],
        "benign_false_positive": canary_res["benign_false_positive"],
        "invariants_passed": inv_ok,
        "invariant_errors": inv_errors,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    passed = (
        scan_res["residual_sensitive_count"] == 0
        and canary_res["canary_recall"] == 1.0
        and canary_res["benign_false_positive"] == 0
        and inv_ok
    )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
