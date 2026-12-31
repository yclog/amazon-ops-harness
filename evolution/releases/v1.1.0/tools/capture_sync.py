#!/usr/bin/env python3
"""Non-blocking capture orchestrator: runs outer collectors safely and records health without risking core ops."""

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collectors.codex_sessions import scan_codex_sessions
from collectors.excel_changes import scan_authorized_artifacts
from kernel.tool_runtime import record_capture_health

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def run_capture(
    root: Path,
    *,
    include_sessions: bool = False,
    sessions_dir: Path | None = None,
    emit_shared_events: bool = True,
) -> dict:
    r = root.resolve()
    report: dict = {"ok": True, "collectors": {}}

    # 1. Read-only Excel semantic diff against local draft snapshots
    try:
        excel_res = scan_authorized_artifacts(r, emit_shared_events=emit_shared_events)
        report["collectors"]["excel_changes"] = {"ok": True, **excel_res}
    except Exception as exc:
        record_capture_health(r, "excel_changes", "error", {"error": str(exc)})
        report["collectors"]["excel_changes"] = {"ok": False, "error": str(exc)}

    # 2. Optional authorized local Codex session fallback scanner (stores raw text strictly locally!)
    if include_sessions:
        try:
            sess_res = scan_codex_sessions(r, sessions_dir=sessions_dir)
            report["collectors"]["codex_sessions"] = {"ok": True, **sess_res}
        except Exception as exc:
            record_capture_health(r, "codex_sessions", "error", {"error": str(exc)})
            report["collectors"]["codex_sessions"] = {"ok": False, "error": str(exc)}

    return report


def main():
    parser = argparse.ArgumentParser(description="Run non-blocking outer collectors into local runtime / sanitized events.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--include-sessions", action="store_true", help="Also run authorized local Codex JSONL fallback scan (stays local)")
    parser.add_argument("--sessions-dir", default=None)
    parser.add_argument("--local-only", action="store_true", help="Do not emit shared events into memory/events/")
    args = parser.parse_args()

    res = run_capture(
        Path(args.root),
        include_sessions=args.include_sessions,
        sessions_dir=Path(args.sessions_dir) if args.sessions_dir else None,
        emit_shared_events=not args.local_only,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
