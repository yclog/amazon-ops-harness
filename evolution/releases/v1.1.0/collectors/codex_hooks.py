#!/usr/bin/env python3
"""Official Codex Hooks receiver writing strictly to local gitignored observations.db (zero LLM calls, zero Git push)."""

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.tool_runtime import record_capture_health, record_local_observation

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
SUPPORTED_HOOK_EVENTS = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "Interrupt"}


def handle_hook_payload(root: Path, payload: dict) -> dict:
    event_name = str(payload.get("hook_event_name") or payload.get("event") or "unknown")
    if event_name not in SUPPORTED_HOOK_EVENTS:
        record_capture_health(root, "codex_hooks", "format_drift", {"unknown_event": event_name})
        return {"ok": True, "stored": False, "reason": f"unsupported_hook_event:{event_name}"}

    loid = record_local_observation(
        root,
        source="codex_hooks",
        event_name=event_name,
        session_id=payload.get("session_id"),
        turn_id=payload.get("turn_id"),
        project_path=payload.get("cwd") or payload.get("project_path"),
        payload=payload,
    )
    record_capture_health(root, "codex_hooks", "ok", {"event_name": event_name})
    return {"ok": True, "stored": True, "local_obs_id": loid, "event_name": event_name}


def print_hooks_config(root: Path) -> str:
    script = str((root / "collectors" / "codex_hooks.py").resolve())
    cfg = {
        "hooks": {
            ev: [{"hooks": [{"type": "command", "command": f"python \"{script}\" --event {ev}"}]}]
            for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Interrupt")
        }
    }
    return json.dumps(cfg, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description="Receive official Codex hook JSON on stdin into local observations.db.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--event", default=None)
    parser.add_argument("--print-config", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()

    if args.print_config:
        print(print_hooks_config(root))
        return

    raw = sys.stdin.read().strip()
    if not raw:
        print(json.dumps({"ok": False, "error": "empty_stdin"}, ensure_ascii=False))
        sys.exit(0)  # Never block Codex turn on empty hook stdin
    try:
        payload = json.loads(raw)
        if args.event and "hook_event_name" not in payload:
            payload["hook_event_name"] = args.event
        res = handle_hook_payload(root, payload)
    except Exception as exc:
        record_capture_health(root, "codex_hooks", "error", {"error": str(exc)})
        res = {"ok": False, "error": str(exc)}
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
