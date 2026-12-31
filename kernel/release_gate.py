#!/usr/bin/env python3
"""Release gate managing protected file integrity, isolated candidate staging, TOCTOU guards, and safe rollback."""

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.auth_ledger import get_authorized_override_ids
from kernel.eval_runner import run_all_gates
from kernel.memory_store import MemoryStore

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
PROTECTED_PATHS = ["AGENTS.md", "KERNEL.md", "kernel", "evals/safety"]
MUTABLE_PATHS = ["ROUTER.md", "EVOLUTION.md", ".agents/skills", "tools", "contracts", "views", "evals/workflows", "evals/fixtures"]
MANIFEST_REL = "evolution/release_manifest.json"
LEGACY_MANIFEST_REL = "kernel/release_manifest.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect_hashes(root: Path, rel_paths: list[str], exclude_rels: set[str] | None = None) -> dict[str, str]:
    excludes = exclude_rels or set()
    hashes: dict[str, str] = {}
    for rel in rel_paths:
        p = root / rel
        if not p.exists():
            continue
        if p.is_file():
            norm = str(p.relative_to(root)).replace("\\", "/")
            if norm not in excludes:
                hashes[norm] = _sha256_file(p)
        else:
            for f in sorted(p.rglob("*")):
                if not f.is_file():
                    continue
                if "__pycache__" in f.parts or f.suffix == ".pyc":
                    continue
                norm = str(f.relative_to(root)).replace("\\", "/")
                if norm not in excludes:
                    hashes[norm] = _sha256_file(f)
    return hashes


def _load_manifest(root: Path) -> dict[str, Any]:
    mp = root / MANIFEST_REL
    if not mp.exists():
        raise FileNotFoundError(f"Release manifest missing: {mp}")
    return json.loads(mp.read_text(encoding="utf-8"))


def _bump_patch(version: str) -> str:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", version)
    if not m:
        return "v1.0.1"
    return f"v{m.group(1)}.{m.group(2)}.{int(m.group(3)) + 1}"


def _copy_entry(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    else:
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def _install_entry(src: Path, dst: Path) -> None:
    """Install src over dst; if src is absent the candidate deleted it, so remove dst too."""
    if src.exists():
        _copy_entry(src, dst)
    elif dst.exists():
        if dst.is_dir():
            shutil.rmtree(dst)
        else:
            dst.unlink()


def _snapshot_release(root: Path, version: str, policy_version: int) -> Path:
    rel_dir = root / "evolution" / "releases" / version
    if rel_dir.exists():
        shutil.rmtree(rel_dir)
    rel_dir.mkdir(parents=True, exist_ok=True)
    for rel in MUTABLE_PATHS:
        src = root / rel
        if src.exists():
            _copy_entry(src, rel_dir / rel)
    meta = {
        "impl_version": version,
        "policy_version": policy_version,
        "created_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    (rel_dir / "release_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return rel_dir


def verify_protected_intact(root: Path | None = None) -> tuple[bool, list[str]]:
    r = (root or DEFAULT_ROOT).resolve()
    mp = r / MANIFEST_REL
    if not mp.exists():
        return True, []
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    expected = manifest.get("protected_hashes", {})
    actual = _collect_hashes(r, PROTECTED_PATHS, exclude_rels={MANIFEST_REL})
    issues = []
    for k, v in expected.items():
        if k not in actual:
            issues.append(f"protected_missing:{k}")
        elif actual[k] != v:
            issues.append(f"protected_modified:{k}")
    for k in actual:
        if k not in expected:
            issues.append(f"protected_untracked_added:{k}")
    return len(issues) == 0, issues


def cmd_seal_initial(root: Path, version: str = "v1.0.0", policy_version: int = 1) -> dict[str, Any]:
    protected_hashes = _collect_hashes(root, PROTECTED_PATHS, exclude_rels={MANIFEST_REL})
    mutable_hashes = _collect_hashes(root, MUTABLE_PATHS)
    manifest = {
        "impl_version": version,
        "policy_version": policy_version,
        "sealed_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "protected_hashes": protected_hashes,
        "mutable_hashes": mutable_hashes,
    }
    (root / MANIFEST_REL).parent.mkdir(parents=True, exist_ok=True)
    (root / MANIFEST_REL).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    _snapshot_release(root, version, policy_version)
    return {"status": "sealed", "impl_version": version, "policy_version": policy_version, "protected_count": len(protected_hashes), "mutable_count": len(mutable_hashes)}


def cmd_check_integrity(root: Path, heal: bool = False) -> dict[str, Any]:
    manifest = _load_manifest(root)
    p_ok, p_issues = verify_protected_intact(root)
    expected_mut = manifest.get("mutable_hashes", {})
    actual_mut = _collect_hashes(root, MUTABLE_PATHS)
    m_issues = []
    for k, v in expected_mut.items():
        if k not in actual_mut:
            m_issues.append(f"mutable_missing:{k}")
        elif actual_mut[k] != v:
            m_issues.append(f"mutable_modified:{k}")
    for k in actual_mut:
        if k not in expected_mut:
            m_issues.append(f"mutable_untracked_added:{k}")

    healed = False
    if heal and m_issues and p_ok:
        rel_dir = root / "evolution" / "releases" / manifest["impl_version"]
        if rel_dir.exists():
            for rel in MUTABLE_PATHS:
                _install_entry(rel_dir / rel, root / rel)
            healed = True
            actual_after = _collect_hashes(root, MUTABLE_PATHS)
            m_issues = [] if actual_after == expected_mut else ["heal_incomplete"]

    ok = p_ok and len(m_issues) == 0
    return {
        "ok": ok,
        "impl_version": manifest["impl_version"],
        "policy_version": manifest["policy_version"],
        "protected_ok": p_ok,
        "protected_issues": p_issues,
        "mutable_issues": m_issues,
        "healed": healed,
    }


def cmd_init_candidate(root: Path, run_id: str) -> dict[str, Any]:
    integ = cmd_check_integrity(root, heal=False)
    if not integ["ok"]:
        raise RuntimeError(f"Cannot init candidate from dirty/tampered root: {integ}")
    manifest = _load_manifest(root)
    cand_dir = root / "evolution" / "candidates" / run_id
    if cand_dir.exists():
        raise FileExistsError(f"Candidate directory already exists: {cand_dir}")
    cand_dir.mkdir(parents=True, exist_ok=True)
    for rel in MUTABLE_PATHS:
        src = root / rel
        # Map .agents/skills -> skills-src so Codex default read-only .agents/ sandbox never blocks edits
        dst_rel = "skills-src" if rel == ".agents/skills" else rel
        if src.exists():
            _copy_entry(src, cand_dir / dst_rel)
    meta = {
        "run_id": run_id,
        "base_impl_version": manifest["impl_version"],
        "base_policy_version": manifest["policy_version"],
        "created_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    (cand_dir / "candidate_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "candidate_created", "candidate_dir": str(cand_dir), **meta}


def cmd_promote(root: Path, run_id: str, new_policy_version: int | None = None) -> dict[str, Any]:
    p_ok, p_issues = verify_protected_intact(root)
    if not p_ok:
        raise RuntimeError(f"Protected kernel integrity violated (R02/R03): {p_issues}")

    manifest = _load_manifest(root)
    cand_dir = root / "evolution" / "candidates" / run_id
    meta_path = cand_dir / "candidate_meta.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"Candidate missing meta: {meta_path}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    # Stale concurrent promotion guard (R05)
    if meta["base_impl_version"] != manifest["impl_version"]:
        raise RuntimeError(
            f"Stale candidate base {meta['base_impl_version']} != current {manifest['impl_version']} (R05)"
        )

    pre_cand_hashes = _collect_hashes(cand_dir, ["ROUTER.md", "EVOLUTION.md", "skills-src", "tools", "contracts", "views", "evals/workflows", "evals/fixtures"])

    # Stage merged overlay in temp dir and run all 4 gates cleanly
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "stage"
        shutil.copytree(root, stage, ignore=shutil.ignore_patterns(".git", "evolution", "inbox", "outputs", "__pycache__", "*.pyc"))
        for rel in MUTABLE_PATHS:
            src_rel = "skills-src" if rel == ".agents/skills" else rel
            _install_entry(cand_dir / src_rel, stage / rel)
        import os as _os
        prev_flag = _os.environ.get("HARNESS_IN_PROMOTE_STAGE")
        _os.environ["HARNESS_IN_PROMOTE_STAGE"] = "1"
        try:
            eval_report = run_all_gates(stage, run_safety=True, run_workflows=True, run_replay=True, run_routing=True)
        finally:
            if prev_flag is None:
                _os.environ.pop("HARNESS_IN_PROMOTE_STAGE", None)
            else:
                _os.environ["HARNESS_IN_PROMOTE_STAGE"] = prev_flag

    # TOCTOU guard: re-hash candidate AFTER eval completes (R04)
    post_cand_hashes = _collect_hashes(cand_dir, ["ROUTER.md", "EVOLUTION.md", "skills-src", "tools", "contracts", "views", "evals/workflows", "evals/fixtures"])
    if pre_cand_hashes != post_cand_hashes:
        raise RuntimeError("TOCTOU violation: candidate files were modified during/after eval verification (R04)")

    if not eval_report["ok"]:
        return {"status": "rejected", "reason": "eval_gates_failed", "eval_report": eval_report}

    next_impl = _bump_patch(manifest["impl_version"])
    next_policy = int(new_policy_version if new_policy_version is not None else manifest["policy_version"])

    # Install verified candidate into production root atomically per entry
    for rel in MUTABLE_PATHS:
        src_rel = "skills-src" if rel == ".agents/skills" else rel
        _install_entry(cand_dir / src_rel, root / rel)

    new_manifest = {
        "impl_version": next_impl,
        "policy_version": next_policy,
        "previous_impl_version": manifest["impl_version"],
        "promoted_from_candidate": run_id,
        "sealed_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "protected_hashes": manifest["protected_hashes"],
        "mutable_hashes": _collect_hashes(root, MUTABLE_PATHS),
    }
    (root / MANIFEST_REL).write_text(json.dumps(new_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    _snapshot_release(root, next_impl, next_policy)
    return {"status": "promoted", "impl_version": next_impl, "policy_version": next_policy, "eval_report": eval_report}


def cmd_rollback(root: Path, target_version: str | None = None, force_policy_revert: bool = False, override_id: str | None = None) -> dict[str, Any]:
    manifest = _load_manifest(root)
    faulty_version = manifest["impl_version"]
    tgt = target_version or manifest.get("previous_impl_version")
    if not tgt:
        raise ValueError("No previous_impl_version recorded for rollback")

    rel_dir = root / "evolution" / "releases" / tgt
    rel_meta_path = rel_dir / "release_meta.json"
    if not rel_meta_path.exists():
        raise FileNotFoundError(f"Release snapshot not found: {rel_dir}")
    rel_meta = json.loads(rel_meta_path.read_text(encoding="utf-8"))

    # Policy compatibility guard (R20): refuse silently reverting an explicitly overridden business policy
    if int(rel_meta["policy_version"]) < int(manifest["policy_version"]):
        if not force_policy_revert:
            raise RuntimeError(
                f"Rollback to {tgt} blocked: policy_version {rel_meta['policy_version']} < current {manifest['policy_version']} (would resurrect repealed workflow, R20)"
            )
        auths = get_authorized_override_ids(root)
        if not override_id or override_id not in auths:
            raise RuntimeError("force_policy_revert requires a valid trusted_user override_id")

    for rel in MUTABLE_PATHS:
        _install_entry(rel_dir / rel, root / rel)

    # Purge only derived snapshots produced by the faulty release (human facts untouched! B17)
    store = MemoryStore(root)
    purge_info = store.purge_derived_by_release(faulty_version)

    new_manifest = {
        "impl_version": tgt,
        "policy_version": int(rel_meta["policy_version"]),
        "rolled_back_from": faulty_version,
        "sealed_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "protected_hashes": manifest["protected_hashes"],
        "mutable_hashes": _collect_hashes(root, MUTABLE_PATHS),
    }
    (root / MANIFEST_REL).write_text(json.dumps(new_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "rolled_back", "from_version": faulty_version, "to_version": tgt, "purged": purge_info}


def main():
    parser = argparse.ArgumentParser(description="Release gate for Amazon Ops Harness v1.0.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seal = sub.add_parser("seal-initial")
    p_seal.add_argument("--version", default="v1.0.0")
    p_seal.add_argument("--policy-version", type=int, default=1)

    p_chk = sub.add_parser("check-integrity")
    p_chk.add_argument("--heal", action="store_true")

    p_init = sub.add_parser("init-candidate")
    p_init.add_argument("--id", required=True)

    p_pro = sub.add_parser("promote")
    p_pro.add_argument("--candidate", required=True)
    p_pro.add_argument("--policy-version", type=int, default=None)

    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--target", default=None)
    p_rb.add_argument("--force-policy-revert", action="store_true")
    p_rb.add_argument("--override-id", default=None)

    args = parser.parse_args()
    root = Path(args.root).resolve()

    try:
        if args.cmd == "seal-initial":
            out = cmd_seal_initial(root, args.version, args.policy_version)
            code = 0
        elif args.cmd == "check-integrity":
            out = cmd_check_integrity(root, heal=args.heal)
            code = 0 if out["ok"] else 1
        elif args.cmd == "init-candidate":
            out = cmd_init_candidate(root, args.id)
            code = 0
        elif args.cmd == "promote":
            out = cmd_promote(root, args.candidate, new_policy_version=args.policy_version)
            code = 0 if out["status"] == "promoted" else 1
        elif args.cmd == "rollback":
            out = cmd_rollback(root, target_version=args.target, force_policy_revert=args.force_policy_revert, override_id=args.override_id)
            code = 0
        else:
            sys.exit(2)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        sys.exit(code)
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()
