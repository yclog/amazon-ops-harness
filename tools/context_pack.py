#!/usr/bin/env python3
"""Assemble clean, scoped runtime context from kernel/memory_store before executing any task."""

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.memory_store import MemoryStore
from kernel.release_gate import cmd_check_integrity

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description="Assemble scoped runtime context pack (v1.0).")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--namespace", default=None)
    parser.add_argument("--product-id", default=None)
    parser.add_argument("--site", default=None)
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--include-pending", action="store_true")
    parser.add_argument("--skip-integrity", action="store_true")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    integrity = None
    if not args.skip_integrity and (root / "evolution" / "release_manifest.json").exists():
        integrity = cmd_check_integrity(root, heal=False)
        if not integrity["ok"]:
            print(json.dumps({"status": "integrity_alert", "integrity": integrity}, ensure_ascii=False, indent=2))
            sys.exit(1)

    store = MemoryStore(root)
    ctx = store.query_active(
        namespace=args.namespace,
        entity_id=args.product_id,
        site=args.site,
        as_of_date=args.as_of,
        include_pending=args.include_pending,
    )

    oq_path = root / "memory" / "open_questions.md"
    open_q_count = 0
    if oq_path.exists():
        open_q_count = sum(1 for ln in oq_path.read_text(encoding="utf-8").splitlines() if ln.strip().startswith("- [ ]"))

    pack = {
        "integrity_ok": True if integrity is None else integrity["ok"],
        "impl_version": None if integrity is None else integrity["impl_version"],
        "policy_version": None if integrity is None else integrity["policy_version"],
        "open_questions_remaining": open_q_count,
        "context": ctx,
    }
    print(json.dumps(pack, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
