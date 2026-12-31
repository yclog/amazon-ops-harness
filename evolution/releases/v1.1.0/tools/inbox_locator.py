#!/usr/bin/env python3
"""Locate recent exported Excel/CSV files in inbox/ (and optionally ~/Downloads without auto-importing)."""

import argparse
import json
from datetime import datetime
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
SUPPORTED = {".xlsx", ".xlsm", ".csv", ".txt", ".png", ".jpg", ".jpeg", ".pdf"}


def list_recent(folder: Path, limit: int = 10) -> list[dict]:
    if not folder.exists():
        return []
    files = [
        p for p in folder.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.name != "README.md" and p.suffix.lower() in SUPPORTED
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [
        {
            "name": p.name,
            "path": str(p),
            "size_bytes": p.stat().st_size,
            "modified_at": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
        }
        for p in files[:limit]
    ]


def main():
    parser = argparse.ArgumentParser(description="List candidate input files in inbox/ and optionally Downloads.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--scan-downloads", action="store_true")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    root = Path(args.root).resolve()
    out = {"inbox": list_recent(root / "inbox", args.limit)}
    if args.scan_downloads:
        out["downloads_candidates"] = list_recent(Path.home() / "Downloads", args.limit)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
