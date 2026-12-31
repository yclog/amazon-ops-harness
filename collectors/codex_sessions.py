r"""Authorized local fallback scanner for Codex session JSONL files (C18-C22).

Strict rules:
- Exact OS-aware project path boundary check (C:\Users\A\AmazonOps-backup NEVER matches AmazonOps).
- Byte-offset cursor advances ONLY after successful commit; incomplete trailing JSONL line stays for next scan (C19).
- Unknown JSONL format records 'format_drift' in capture_health without crashing business operations (C20).
- Excludes system preambles and pasted historical model reports from human correction signals (C18).
- Raw dialogue text is stored ONLY in gitignored memory/runtime/observations.db, NEVER in Git/memory/events/ (C22).
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from kernel.tool_runtime import (
    get_cursor,
    record_capture_health,
    record_local_observation,
    set_cursor,
)

# Heuristics excluding pasted historical reports / AGENTS preambles (C18)
_REPORT_MARKERS = (
    "# Amazon Ops Harness",
    "# AGENTS.md",
    "<CONTEXT_SUMMARY>",
    "<SYSTEM_MESSAGE>",
    "## Standards｜",
    "## Spec｜",
    "tokens used",
)


def normalize_project_path(raw: str | Path) -> str:
    """Normalize POSIX and Windows paths (drive case, backslashes, symlinks, trailing slash) consistently."""
    raw_str = str(raw or "").strip()
    if raw_str and not re.match(r"^[A-Za-z]:\\", raw_str):
        try:
            p = Path(raw_str)
            if p.exists():
                raw_str = str(p.resolve())
        except OSError:
            pass
    s = raw_str.replace("\\", "/")
    # Collapse repeated slashes except UNC prefix
    if s.startswith("//"):
        s = "//" + re.sub(r"/+", "/", s[2:])
    else:
        s = re.sub(r"/+", "/", s)
    s = s.rstrip("/")
    # Windows drive letter path normalization (case-insensitive)
    if re.match(r"^[A-Za-z]:(/|$)", s):
        s = s.lower()
    elif os.name == "nt":
        s = s.lower()
    return s


def is_authorized_project_path(session_cwd: str | None, authorized_root: str | Path) -> bool:
    """Exact directory boundary match (never substring matching!)."""
    if not session_cwd:
        return False
    norm_sess = normalize_project_path(session_cwd)
    norm_auth = normalize_project_path(authorized_root)
    if not norm_auth:
        return False
    return norm_sess == norm_auth or norm_sess.startswith(norm_auth + "/")


def classify_user_message(text: str) -> str:
    """Classify extracted user-role text so pasted reports are never treated as independent corrections (C18)."""
    clean = text.strip()
    if not clean:
        return "empty"
    if any(m in clean for m in _REPORT_MARKERS):
        return "pasted_or_system_report"
    if len(clean) > 1500 and (clean.count("\n# ") >= 2 or clean.count("```") >= 2):
        return "pasted_or_system_report"
    return "human_turn"


def _extract_event(obj: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Return (kind, session_cwd, text_or_none) from known Codex JSONL record layouts.

    Returns ('unknown_format', None, None) if schema drifts (C20).
    """
    etype = obj.get("type")
    if etype == "session_meta":
        payload = obj.get("payload") or {}
        return "session_meta", payload.get("cwd") or obj.get("cwd"), None
    if etype == "response_item":
        payload = obj.get("payload") or {}
        role = payload.get("role")
        cwd = payload.get("cwd")
        if role == "user":
            content = payload.get("content")
            if isinstance(content, str):
                return "user_message", cwd, content
            if isinstance(content, list):
                parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") in ("input_text", "text")]
                return "user_message", cwd, "\n".join(p for p in parts if p)
        return "other_known", cwd, None
    if etype in ("turn_context", "event_msg", "compacted"):
        payload = obj.get("payload") or {}
        return "other_known", payload.get("cwd"), None
    if etype is None:
        return "unknown_format", None, None
    return "unknown_format", None, None


def scan_codex_sessions(
    root: Path,
    sessions_dir: Path | None = None,
    *,
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    """Incrementally scan authorized project Codex JSONL files into LOCAL observations.db only."""
    r = root.resolve()
    auth = authorized_root if authorized_root is not None else r
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    base_dir = sessions_dir or (codex_home / "sessions")

    if not base_dir.exists():
        record_capture_health(r, "codex_sessions", "not_found", {"sessions_dir": str(base_dir)})
        return {"ok": True, "files_scanned": 0, "human_turns_saved": 0, "reports_excluded": 0, "format_drifts": 0, "partial_lines_deferred": 0}

    files = sorted(base_dir.rglob("*.jsonl"))
    files_scanned = 0
    human_saved = 0
    reports_excluded = 0
    format_drifts = 0
    partial_deferred = 0

    for fp in files:
        files_scanned += 1
        cursor_key = f"codex_session:{fp.resolve()}"
        offset, _ = get_cursor(r, cursor_key)
        fsize = fp.stat().st_size
        if fsize < offset:
            offset = 0  # File truncated/replaced

        raw_bytes = fp.read_bytes()
        # First pass to read session cwd from header if needed
        session_cwd: str | None = None
        if offset > 0:
            header_line = raw_bytes.split(b"\n", 1)[0]
            try:
                h_obj = json.loads(header_line.decode("utf-8"))
                _, session_cwd, _ = _extract_event(h_obj)
            except Exception:
                pass

        pos = offset
        new_offset = offset
        while pos < len(raw_bytes):
            nl = raw_bytes.find(b"\n", pos)
            if nl == -1:
                # Incomplete trailing line (no newline yet) — defer without advancing cursor (C19)!
                partial_deferred += 1
                break
            line_bytes = raw_bytes[pos : nl + 1]
            try:
                obj = json.loads(line_bytes.decode("utf-8"))
            except Exception:
                # Corrupt/partial line at end of file — leave cursor BEFORE this line
                if nl + 1 >= len(raw_bytes):
                    partial_deferred += 1
                    break
                # Mid-file corrupt line: log drift and step past it so stream doesn't wedge forever
                format_drifts += 1
                record_capture_health(r, "codex_sessions", "format_drift", {"file": fp.name, "byte_offset": pos})
                pos = nl + 1
                new_offset = pos
                continue

            kind, row_cwd, text = _extract_event(obj)
            if row_cwd:
                session_cwd = row_cwd

            if kind == "unknown_format":
                format_drifts += 1
                record_capture_health(r, "codex_sessions", "format_drift", {"file": fp.name, "keys": sorted(obj.keys())[:10]})
            elif kind == "user_message" and text and is_authorized_project_path(session_cwd, auth):
                cls = classify_user_message(text)
                if cls == "human_turn":
                    record_local_observation(
                        r,
                        source="codex_sessions",
                        event_name="user_message",
                        session_id=fp.stem,
                        project_path=session_cwd,
                        payload={"classification": "human_turn", "text": text, "byte_offset": pos},
                    )
                    human_saved += 1
                elif cls == "pasted_or_system_report":
                    reports_excluded += 1

            pos = nl + 1
            new_offset = pos

        if new_offset != offset:
            set_cursor(r, cursor_key, new_offset, fsize)

    status = "format_drift" if format_drifts > 0 else "ok"
    res = {
        "ok": True,
        "files_scanned": files_scanned,
        "human_turns_saved": human_saved,
        "reports_excluded": reports_excluded,
        "format_drifts": format_drifts,
        "partial_lines_deferred": partial_deferred,
    }
    record_capture_health(r, "codex_sessions", status, res)
    return res
