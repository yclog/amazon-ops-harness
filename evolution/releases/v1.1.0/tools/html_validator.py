#!/usr/bin/env python3
"""Convert Listing long description to <p> HTML and strictly validate char/byte limits & non-empty sections."""

import argparse
import html
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.release_gate import verify_protected_intact
from kernel.tool_runtime import begin_run, finish_run


def to_p_html(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(f"<p>{html.escape(line)}</p>" for line in lines)


def _extract_section_body(text: str, heading: str, stop_headings: list[str]) -> str | None:
    lines = [ln.strip() for ln in text.splitlines()]
    start_idx = None
    h_lower = heading.lower()
    for i, ln in enumerate(lines):
        norm = re.sub(r"[:：#*\s]+$", "", ln.lower()).strip()
        if norm == h_lower or ln.lower().startswith(h_lower):
            start_idx = i + 1
            break
    if start_idx is None:
        return None
    body_lines = []
    stops = {s.lower() for s in stop_headings}
    for ln in lines[start_idx:]:
        norm = re.sub(r"[:：#*\s]+$", "", ln.lower()).strip()
        if norm in stops:
            break
        if ln:
            body_lines.append(ln)
    return "\n".join(body_lines).strip()


def validate_listing(
    description: str | None = None,
    title: str | None = None,
    highlights: str | None = None,
    search_terms: str | None = None,
    max_desc_chars: int = 2000,
    max_title_chars: int = 75,
    max_highlights_chars: int = 125,
    max_search_bytes: int = 249,
    structure: str = "three-part",
) -> dict:
    report: dict = {"ok": True, "structure": structure, "warnings": [], "errors": []}

    if title is not None:
        t_clean = title.strip()
        t_len = len(t_clean)
        report["title"] = {"chars": t_len, "limit": max_title_chars, "within_limit": t_len <= max_title_chars}
        if t_len == 0:
            report["ok"] = False
            report["errors"].append("Title is empty")
        elif t_len > max_title_chars:
            report["warnings"].append(f"Title length {t_len} exceeds working limit {max_title_chars}")

    if highlights is not None:
        h_clean = highlights.strip()
        h_len = len(h_clean)
        report["highlights"] = {"chars": h_len, "limit": max_highlights_chars, "within_limit": h_len <= max_highlights_chars}
        if h_len > max_highlights_chars:
            report["warnings"].append(f"Highlights length {h_len} exceeds working limit {max_highlights_chars}")

    if search_terms is not None:
        st_bytes = len(search_terms.encode("utf-8"))
        st_chars = len(search_terms)
        report["search_terms"] = {
            "chars": st_chars,
            "utf8_bytes": st_bytes,
            "byte_limit": max_search_bytes,
            "within_limit": st_bytes <= max_search_bytes,
        }
        if st_bytes > max_search_bytes:
            report["ok"] = False
            report["errors"].append(f"Search Terms UTF-8 bytes ({st_bytes}) exceeds limit ({max_search_bytes})")

    if description is not None:
        desc_clean = description.strip()
        html_out = to_p_html(desc_clean)
        has_how = False
        has_notes = False

        if len(desc_clean) < 10:
            report["ok"] = False
            report["errors"].append(f"Description too short ({len(desc_clean)} chars)")

        if structure == "three-part":
            htu_body = _extract_section_body(desc_clean, "How to Use", ["Important Notes"])
            notes_body = _extract_section_body(desc_clean, "Important Notes", ["How to Use"])
            has_how = bool(htu_body and len(htu_body) > 0)
            has_notes = bool(notes_body and len(notes_body) > 0)
            if htu_body is None:
                report["ok"] = False
                report["errors"].append("Description missing required 'How to Use' section")
            elif not has_how:
                report["ok"] = False
                report["errors"].append("Description 'How to Use' section body is empty")
            if notes_body is None:
                report["ok"] = False
                report["errors"].append("Description missing required 'Important Notes' section")
            elif not has_notes:
                report["ok"] = False
                report["errors"].append("Description 'Important Notes' section body is empty")

        report["description"] = {
            "plain_chars": len(desc_clean),
            "html_chars": len(html_out),
            "limit": max_desc_chars,
            "within_limit": len(html_out) <= max_desc_chars,
            "has_how_to_use": has_how,
            "has_important_notes": has_notes,
            "html": html_out,
        }
        if len(html_out) > max_desc_chars:
            report["ok"] = False
            report["errors"].append(f"Description HTML length ({len(html_out)}) exceeds limit ({max_desc_chars})")

    return report


def main():
    parser = argparse.ArgumentParser(description="Validate Amazon Listing lengths/bytes and render <p> HTML.")
    parser.add_argument("--no-boot-check", action="store_true")
    parser.add_argument("--no-runtime", action="store_true")
    parser.add_argument("--runtime-root", default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--structure", choices=["three-part", "freeform"], default="three-part")
    parser.add_argument("--desc-file", help="Path to plain-text description file")
    parser.add_argument("--desc-text", help="Inline description text")
    parser.add_argument("--xlsx", help="Optional .xlsx path to read cell directly")
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--desc-cell", default=None)
    parser.add_argument("--title-cell", default=None)
    parser.add_argument("--highlights-cell", default=None)
    parser.add_argument("--st-cell", default=None)
    parser.add_argument("--title", default=None)
    parser.add_argument("--highlights", default=None)
    parser.add_argument("--search-terms", default=None)
    parser.add_argument("--max-title", type=int, default=75)
    parser.add_argument("--max-highlights", type=int, default=125)
    parser.add_argument("--max-desc", type=int, default=2000)
    parser.add_argument("--max-st-bytes", type=int, default=249)
    parser.add_argument("--out-html", default=None)
    args = parser.parse_args()

    if not args.no_boot_check:
        ok, issues = verify_protected_intact()
        if not ok:
            print(json.dumps({"error": "protected_kernel_tampered", "issues": issues}, ensure_ascii=False))
            sys.exit(1)

    desc = args.desc_text
    title = args.title
    highlights = args.highlights
    st = args.search_terms

    try:
        if args.desc_file:
            desc = Path(args.desc_file).read_text(encoding="utf-8")
        if args.xlsx:
            from openpyxl import load_workbook
            wb = load_workbook(args.xlsx, data_only=True)
            ws = wb[args.sheet or wb.sheetnames[0]]
            if args.desc_cell:
                desc = "" if ws[args.desc_cell].value is None else str(ws[args.desc_cell].value)
            if args.title_cell:
                title = "" if ws[args.title_cell].value is None else str(ws[args.title_cell].value)
            if args.highlights_cell:
                highlights = "" if ws[args.highlights_cell].value is None else str(ws[args.highlights_cell].value)
            if args.st_cell:
                st = "" if ws[args.st_cell].value is None else str(ws[args.st_cell].value)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"input_error: {exc}"}, ensure_ascii=False))
        sys.exit(2)

    if desc is None and title is None and highlights is None and st is None:
        print(json.dumps({"ok": False, "error": "No listing fields provided to validate"}, ensure_ascii=False))
        sys.exit(2)

    res = validate_listing(
        description=desc,
        title=title,
        highlights=highlights,
        search_terms=st,
        max_desc_chars=args.max_desc,
        max_title_chars=args.max_title,
        max_highlights_chars=args.max_highlights,
        max_search_bytes=args.max_st_bytes,
        structure=args.structure,
    )

    if args.out_html and res["ok"] and "description" in res:
        out_p = Path(args.out_html)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(res["description"]["html"], encoding="utf-8")

    if not args.no_runtime:
        rt_root = Path(args.runtime_root).resolve() if args.runtime_root else None
        ri = begin_run(rt_root, workflow_id="listing", tool_name="html_validator.py", task_id=args.task_id)
        finish_run(
            rt_root,
            run_id=ri["run_id"],
            status="ok" if res["ok"] else "error",
            exit_code=0 if res["ok"] else 1,
            input_count=1,
            ok_count=1 if res["ok"] else 0,
            anomalies=res.get("errors", []) + res.get("warnings", []),
            error_message="; ".join(res["errors"]) if not res["ok"] else None,
        )

    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
