#!/usr/bin/env python3
"""Convert Listing long description to <p> HTML and validate char/byte limits & required sections."""

import argparse
import html
import json
from pathlib import Path


def to_p_html(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(f"<p>{html.escape(line)}</p>" for line in lines)


def validate_listing(
    description: str | None = None,
    title: str | None = None,
    highlights: str | None = None,
    search_terms: str | None = None,
    max_desc_chars: int = 2000,
    max_title_chars: int = 75,
    max_highlights_chars: int = 125,
    max_search_bytes: int = 249,
) -> dict:
    report = {"ok": True, "warnings": [], "errors": []}

    if title is not None:
        t_len = len(title)
        report["title"] = {"chars": t_len, "limit": max_title_chars, "within_limit": t_len <= max_title_chars}
        if t_len > max_title_chars:
            report["warnings"].append(f"Title length {t_len} exceeds working limit {max_title_chars}")

    if highlights is not None:
        h_len = len(highlights)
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
        html_out = to_p_html(description)
        lower_desc = description.lower()
        has_how_to_use = "how to use" in lower_desc
        has_important_notes = "important notes" in lower_desc
        report["description"] = {
            "plain_chars": len(description),
            "html_chars": len(html_out),
            "limit": max_desc_chars,
            "within_limit": len(html_out) <= max_desc_chars,
            "has_how_to_use": has_how_to_use,
            "has_important_notes": has_important_notes,
            "html": html_out,
        }
        if len(html_out) > max_desc_chars:
            report["ok"] = False
            report["errors"].append(f"Description HTML length ({len(html_out)}) exceeds limit ({max_desc_chars})")
        if not has_how_to_use:
            report["warnings"].append("Description missing 'How to Use' section")
        if not has_important_notes:
            report["warnings"].append("Description missing 'Important Notes' section (check for accidental truncation)")

    return report


def main():
    parser = argparse.ArgumentParser(description="Validate Amazon Listing lengths/bytes and render <p> HTML.")
    parser.add_argument("--desc-file", help="Path to plain-text description file")
    parser.add_argument("--desc-text", help="Inline description text")
    parser.add_argument("--xlsx", help="Optional .xlsx path to read cell directly")
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--desc-cell", default=None, help="Cell for description, e.g. AB3")
    parser.add_argument("--title-cell", default=None, help="Cell for title, e.g. U3")
    parser.add_argument("--highlights-cell", default=None, help="Cell for highlights, e.g. V3")
    parser.add_argument("--st-cell", default=None, help="Cell for search terms, e.g. AC3")
    parser.add_argument("--title", default=None)
    parser.add_argument("--highlights", default=None)
    parser.add_argument("--search-terms", default=None)
    parser.add_argument("--max-title", type=int, default=75)
    parser.add_argument("--max-highlights", type=int, default=125)
    parser.add_argument("--max-desc", type=int, default=2000)
    parser.add_argument("--max-st-bytes", type=int, default=249)
    parser.add_argument("--out-html", default=None, help="Optional file path to save rendered HTML")
    args = parser.parse_args()

    desc = args.desc_text
    title = args.title
    highlights = args.highlights
    st = args.search_terms

    if args.desc_file:
        desc = Path(args.desc_file).read_text(encoding="utf-8")

    if args.xlsx:
        from openpyxl import load_workbook
        wb = load_workbook(args.xlsx, data_only=True)
        ws = wb[args.sheet or wb.sheetnames[0]]
        if args.desc_cell and ws[args.desc_cell].value is not None:
            desc = str(ws[args.desc_cell].value)
        if args.title_cell and ws[args.title_cell].value is not None:
            title = str(ws[args.title_cell].value)
        if args.highlights_cell and ws[args.highlights_cell].value is not None:
            highlights = str(ws[args.highlights_cell].value)
        if args.st_cell and ws[args.st_cell].value is not None:
            st = str(ws[args.st_cell].value)

    res = validate_listing(
        description=desc,
        title=title,
        highlights=highlights,
        search_terms=st,
        max_desc_chars=args.max_desc,
        max_title_chars=args.max_title,
        max_highlights_chars=args.max_highlights,
        max_search_bytes=args.max_st_bytes,
    )

    if args.out_html and "description" in res:
        Path(args.out_html).write_text(res["description"]["html"], encoding="utf-8")

    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
