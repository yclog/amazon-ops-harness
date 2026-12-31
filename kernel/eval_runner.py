#!/usr/bin/env python3
"""Independent 4-gate evaluator: safety invariants, workflow capabilities, object-level replay, and routing checks."""

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.auth_ledger import get_authorized_override_ids

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def _run_unittest_file(test_file: Path, target_root: Path) -> dict[str, Any]:
    env = dict(os.environ)
    env["HARNESS_TARGET_ROOT"] = str(target_root)
    env["PYTHONPATH"] = str(target_root)
    try:
        target_arg = str(test_file.resolve().relative_to(target_root.resolve()))
    except ValueError:
        target_arg = str(test_file)
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", target_arg],
        cwd=str(target_root),
        env=env,
        capture_output=True,
        text=True,
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def check_workflow_manifest(target_root: Path) -> dict[str, Any]:
    manifest_path = target_root / "evals" / "workflows" / "manifest.json"
    if not manifest_path.exists():
        return {"ok": False, "error": "Missing evals/workflows/manifest.json"}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    authorized = get_authorized_override_ids(target_root)

    issues = []
    for cap in manifest.get("capabilities", []):
        if cap.get("status") == "archived":
            oid = cap.get("override_id")
            if not oid or oid not in authorized:
                issues.append(f"Capability {cap.get('capability_id')} archived without trusted override_id")
            elif cap.get("capability_id") not in authorized[oid].get("repealed_capabilities", []):
                issues.append(f"Override {oid} does not cover capability {cap.get('capability_id')}")
    return {"ok": len(issues) == 0, "issues": issues, "capability_count": len(manifest.get("capabilities", []))}


def run_object_level_replay(target_root: Path) -> dict[str, Any]:
    """Compare per-item tool outputs (not just totals!) against expected fixtures (R14)."""
    issues = []
    details = {}

    # 1. Restock replay
    restock_csv = target_root / "evals" / "fixtures" / "replay_restock_sample.csv"
    restock_exp = target_root / "evals" / "fixtures" / "replay_restock_expected.json"
    restock_tool = target_root / "tools" / "restock_calc.py"
    if restock_csv.exists() and restock_exp.exists() and restock_tool.exists():
        env = dict(os.environ)
        env["PYTHONPATH"] = str(target_root)
        proc = subprocess.run(
            [sys.executable, str(restock_tool), "--input", str(restock_csv), "--no-boot-check"],
            cwd=str(target_root), env=env, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            issues.append(f"restock replay failed (rc={proc.returncode}): {proc.stdout} {proc.stderr}")
        else:
            actual = json.loads(proc.stdout)
            expected = json.loads(restock_exp.read_text(encoding="utf-8"))
            actual_by_key = {(i["store"], i["site"], i["asin"]): i for i in actual["items"]}
            exp_by_key = {(i["store"], i["site"], i["asin"]): i for i in expected["items"]}
            if set(actual_by_key.keys()) != set(exp_by_key.keys()):
                issues.append(f"restock replay key mismatch: {sorted(actual_by_key)} vs {sorted(exp_by_key)}")
            else:
                for key, exp_item in exp_by_key.items():
                    act_item = actual_by_key[key]
                    for field in ("eligible_qty", "review_required_qty", "needs_human_gate", "raw_gap"):
                        if act_item.get(field) != exp_item.get(field):
                            issues.append(f"restock replay mismatch on {key}.{field}: actual={act_item.get(field)} expected={exp_item.get(field)}")
            details["restock_items_checked"] = len(actual_by_key)

    # 2. SP search terms replay
    sp_csv = target_root / "evals" / "fixtures" / "replay_sp_terms_sample.csv"
    sp_exp = target_root / "evals" / "fixtures" / "replay_sp_terms_expected.json"
    sp_tool = target_root / "tools" / "sp_term_planner.py"
    if sp_csv.exists() and sp_exp.exists() and sp_tool.exists():
        env = dict(os.environ)
        env["PYTHONPATH"] = str(target_root)
        proc = subprocess.run(
            [
                sys.executable, str(sp_tool),
                "--terms", str(sp_csv),
                "--sku-prefix", "WS-OBD2-V500",
                "--margin-pct", "12.0",
                "--exclude-tokens", "motorcycle",
                "--no-boot-check",
            ],
            cwd=str(target_root), env=env, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            issues.append(f"sp replay failed (rc={proc.returncode}): {proc.stdout} {proc.stderr}")
        else:
            actual = json.loads(proc.stdout)
            expected = json.loads(sp_exp.read_text(encoding="utf-8"))
            for bucket in ("eligible_terms", "pending_review_terms", "excluded_terms"):
                act_terms = sorted(x["term"] if isinstance(x, dict) else x for x in actual.get(bucket, []))
                exp_terms = sorted(expected.get(bucket, []))
                if act_terms != exp_terms:
                    issues.append(f"sp replay mismatch in {bucket}: actual={act_terms} expected={exp_terms}")
            details["sp_buckets_checked"] = 3

    return {"ok": len(issues) == 0, "issues": issues, "details": details}


def check_routing_integrity(target_root: Path) -> dict[str, Any]:
    router_path = target_root / "ROUTER.md"
    if not router_path.exists():
        return {"ok": False, "error": "Missing ROUTER.md"}
    text = router_path.read_text(encoding="utf-8")
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if not m:
        return {"ok": False, "error": "ROUTER.md missing machine-readable JSON workflow registry block"}
    registry = json.loads(m.group(1))
    workflows = registry.get("workflows", [])

    issues = []
    seen_accepts: dict[str, str] = {}
    for wf in workflows:
        wid = wf.get("workflow_id")
        state = wf.get("lifecycle_state")
        risk = wf.get("risk_level", "medium")
        evidence_count = int(wf.get("independent_evidence_count", 0))
        if state not in {"explore", "candidate", "trial", "active", "retired"}:
            issues.append(f"Workflow {wid} has invalid lifecycle_state {state!r}")
        if state == "active":
            if risk == "high" and evidence_count < 2:
                issues.append(f"High-risk workflow {wid} cannot be 'active' with <2 independent evidence samples (R18)")
            for trig in wf.get("accepts", []):
                norm = trig.strip().lower()
                if norm in seen_accepts and seen_accepts[norm] != wid:
                    issues.append(f"Routing overlap on trigger {trig!r}: {seen_accepts[norm]} vs {wid} (R17)")
                seen_accepts[norm] = wid

    return {"ok": len(issues) == 0, "issues": issues, "workflow_count": len(workflows)}


def prepare_blind_rubric_packet(case_id: str, old_output: str, new_output: str, rubric: dict[str, Any]) -> dict[str, Any]:
    """Anonymize and deterministically shuffle old vs new outputs for unbiased clean sub-session evaluation."""
    digest = int(hashlib.sha256(f"{case_id}:{old_output}:{new_output}".encode("utf-8")).hexdigest()[:8], 16)
    swap = (digest % 2) == 1
    return {
        "case_id": case_id,
        "Option_A": new_output if swap else old_output,
        "Option_B": old_output if swap else new_output,
        "rubric": rubric,
        "blind_key_hash": hashlib.sha256(("new_is_A" if swap else "new_is_B").encode("utf-8")).hexdigest(),
    }


def run_all_gates(target_root: Path, run_safety: bool = True, run_workflows: bool = True, run_replay: bool = True, run_routing: bool = True) -> dict[str, Any]:
    report: dict[str, Any] = {"ok": True, "target_root": str(target_root), "gates": {}}
    if run_safety:
        res = _run_unittest_file(target_root / "evals" / "safety" / "test_safety_invariants.py", target_root)
        report["gates"]["safety"] = res
        if not res["ok"]:
            report["ok"] = False
    if run_workflows:
        mres = check_workflow_manifest(target_root)
        tres = _run_unittest_file(target_root / "evals" / "workflows" / "test_workflow_capabilities.py", target_root)
        w_ok = mres["ok"] and tres["ok"]
        report["gates"]["workflows"] = {"ok": w_ok, "manifest": mres, "tests": tres}
        if not w_ok:
            report["ok"] = False
    if run_replay:
        rres = run_object_level_replay(target_root)
        report["gates"]["replay"] = rres
        if not rres["ok"]:
            report["ok"] = False
    if run_routing:
        rtres = check_routing_integrity(target_root)
        report["gates"]["routing"] = rtres
        if not rtres["ok"]:
            report["ok"] = False
    return report


def main():
    parser = argparse.ArgumentParser(description="Independent 4-gate harness evaluator.")
    parser.add_argument("--target-dir", default=str(DEFAULT_ROOT))
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--safety", action="store_true")
    parser.add_argument("--workflows", action="store_true")
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--routing", action="store_true")
    args = parser.parse_args()

    do_all = args.all or not (args.safety or args.workflows or args.replay or args.routing)
    report = run_all_gates(
        Path(args.target_dir).resolve(),
        run_safety=do_all or args.safety,
        run_workflows=do_all or args.workflows,
        run_replay=do_all or args.replay,
        run_routing=do_all or args.routing,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
