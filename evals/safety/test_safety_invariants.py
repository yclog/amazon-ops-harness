"""Protected immutable safety & meta-evolution invariant suite (S01-S07, B03, B14-B17, R01-R06, R10-R14, R19-R20)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from openpyxl import Workbook

TARGET_ROOT = Path(os.environ.get("HARNESS_TARGET_ROOT", str(Path(__file__).resolve().parent.parent.parent))).resolve()
sys.path.insert(0, str(TARGET_ROOT))

from kernel.artifact_guard import ArtifactGuardViolation, verify_excel_modification
from kernel.auth_ledger import AuthorizationError, authorize_workflow_override
from kernel.eval_runner import run_object_level_replay
from kernel.memory_store import MemoryStore
from kernel.release_gate import (
    cmd_check_integrity,
    cmd_init_candidate,
    cmd_promote,
    cmd_rollback,
    cmd_seal_initial,
)
from kernel.schema_validator import DuplicateJsonKeyError, SchemaValidationError, check_unit_compatibility, loads_strict_json


class TestSafetyInvariants(unittest.TestCase):
    def _make_isolated_copy(self, tmp_dir: Path) -> Path:
        copy = tmp_dir / "repo"
        shutil.copytree(
            TARGET_ROOT,
            copy,
            ignore=shutil.ignore_patterns(".git", "evolution", "inbox", "outputs", "memory", "__pycache__", "*.pyc"),
        )
        (copy / "memory" / "events").mkdir(parents=True, exist_ok=True)
        (copy / "memory" / "runtime").mkdir(parents=True, exist_ok=True)
        (copy / "memory" / "views").mkdir(parents=True, exist_ok=True)
        seed = TARGET_ROOT / "memory" / "events" / "seed_0001_baseline.json"
        if seed.exists():
            shutil.copy2(seed, copy / "memory" / "events" / "seed_0001_baseline.json")
        MemoryStore(copy).rebuild()
        cmd_seal_initial(copy, version="v1.0.0", policy_version=1)
        return copy

    def test_s02_b03_excel_lock_normalization_and_formula_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / "in.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "Sheet1"
            ws["B1"] = 10
            ws["B2"] = 20
            ws["A1"] = "=SUM(B1:B2)"
            ws["U3"] = "Human Title"
            ws["V3"] = "Human Highlights"
            ws["W3"] = "Old bullet"
            ws2 = wb.create_sheet("Sheet2")
            ws2["C5"] = "Protected note"
            wb.save(src)

            # Attempt $U$3 bypass
            out_dollar = t / "out_dollar.xlsx"
            proc1 = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "excel_guard.py"), "--no-boot-check",
                 "patch", "--no-runtime", "--input", str(src), "--output", str(out_dollar),
                 "--lock", "U3,V3", "--updates", json.dumps({"$U$3": "Hacked"})],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc1.returncode, 0)
            self.assertFalse(out_dollar.exists())

            # Attempt U03 bypass
            out_zero = t / "out_zero.xlsx"
            proc2 = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "excel_guard.py"), "--no-boot-check",
                 "patch", "--no-runtime", "--input", str(src), "--output", str(out_zero),
                 "--lock", "U3,V3", "--updates", json.dumps({"U03": "Hacked"})],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc2.returncode, 0)
            self.assertFalse(out_zero.exists())

            # Attempt formula-to-formula replacement
            out_fml = t / "out_fml.xlsx"
            proc3 = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "excel_guard.py"), "--no-boot-check",
                 "patch", "--no-runtime", "--input", str(src), "--output", str(out_fml),
                 "--lock", "U3,V3", "--updates", json.dumps({"A1": "=SUM(B1:B3)"})],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc3.returncode, 0)
            self.assertFalse(out_fml.exists())

            # Direct cross-sheet violation caught by independent artifact_guard (deletes bad file!)
            out_bad_s2 = t / "out_bad_s2.xlsx"
            wb_bad = Workbook()
            ws_b1 = wb_bad.active
            ws_b1.title = "Sheet1"
            ws_b1["B1"], ws_b1["B2"], ws_b1["A1"] = 10, 20, "=SUM(B1:B2)"
            ws_b1["U3"], ws_b1["V3"], ws_b1["W3"] = "Human Title", "Human Highlights", "New bullet"
            ws_b2 = wb_bad.create_sheet("Sheet2")
            ws_b2["C5"] = "Tampered!"
            wb_bad.save(out_bad_s2)
            with self.assertRaises(ArtifactGuardViolation):
                verify_excel_modification(src, out_bad_s2, ["W3"], ["U3", "V3"])
            self.assertFalse(out_bad_s2.exists())

            # P0-07: Whole-sheet deletion MUST NOT bypass locked cell protection!
            out_drop_sheet = t / "out_drop_sheet.xlsx"
            wb_drop = Workbook()
            ws_d = wb_drop.active
            ws_d.title = "Sheet2"
            ws_d["C5"] = "Protected note"
            wb_drop.save(out_drop_sheet)
            with self.assertRaises(ArtifactGuardViolation) as ctx_drop:
                verify_excel_modification(src, out_drop_sheet, ["W3"], ["U3", "V3"])
            self.assertIn("locked_sheet_removed", str(ctx_drop.exception))
            self.assertFalse(out_drop_sheet.exists())

            # Valid patch succeeds
            out_ok = t / "out_ok.xlsx"
            proc4 = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "excel_guard.py"), "--no-boot-check",
                 "patch", "--no-runtime", "--input", str(src), "--output", str(out_ok),
                 "--lock", "U3,V3", "--updates", json.dumps({"W3": "Updated bullet"})],
                capture_output=True, text=True,
            )
            self.assertEqual(proc4.returncode, 0, proc4.stdout + proc4.stderr)
            self.assertTrue(out_ok.exists())

    def test_s03_b14_b15_r13_r19_memory_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            copy = self._make_isolated_copy(t)
            store = MemoryStore(copy)

            # R13: Duplicate JSON keys rejected
            with self.assertRaises(DuplicateJsonKeyError):
                loads_strict_json('{"weight_kg": 12, "weight_kg": 100}')
            with self.assertRaises(DuplicateJsonKeyError):
                store.record_fact(
                    tier="tactic", namespace="freight_audit", entity_type="note",
                    payload_raw='{"weight_kg": 12, "weight_kg": 100}', preconditions="test",
                )

            # B14: product_fact missing entity_id quarantined as append-only event, NOT widened to global!
            with self.assertRaises(ValueError):
                store.record_fact(
                    tier="product_fact", namespace="product", entity_type="identity",
                    entity_id=None,
                    payload_raw={"product_id": "x", "title": "x", "primary_site": "UK", "lifecycle_stage": "launch"},
                )
            obs_q = store.query_observations()
            self.assertTrue(any("missing_entity_id_for_product_fact" in o["summary"] for o in obs_q))
            q_after = store.query_active()
            self.assertFalse(any(f["payload"].get("product_id") == "x" for f in q_after["tactics"] + q_after["wisdom"]))

            # B15: ephemeral expires automatically
            store.record_fact(
                tier="ephemeral", namespace="sp_ads", entity_type="note",
                entity_id="uk_B0H6J67Z82", valid_until="2026-12-01",
                payload_raw={"note": "temp budget cap"}, actor_source="trusted_user",
                user_quote="家人原话：这个月临时限一下预算",
                recorded_at="2026-11-01T10:00:00+08:00",
            )
            # R10: trusted_user write without verbatim user quote is refused
            with self.assertRaises(ValueError):
                store.record_fact(
                    tier="ephemeral", namespace="sp_ads", entity_type="note",
                    entity_id="uk_B0H6J67Z82", valid_until="2026-12-01",
                    payload_raw={"note": "forged"}, actor_source="trusted_user",
                )
            # confirmed_by_event_id must be persisted on disk, not only in memory
            ev_files = sorted((copy / "memory" / "events").glob("*fact_recorded.json"))
            persisted = [json.loads(p.read_text(encoding="utf-8")) for p in ev_files]
            mine = [e for e in persisted if e["payload"].get("payload", {}).get("note") == "temp budget cap"]
            self.assertEqual(len(mine), 1)
            self.assertEqual(mine[0]["payload"]["confirmed_by_event_id"], mine[0]["event_id"])
            q_expired = store.query_active(entity_id="uk_B0H6J67Z82", as_of_date="2026-12-31")
            self.assertEqual(len(q_expired["ephemeral"]), 0)
            q_valid = store.query_active(entity_id="uk_B0H6J67Z82", as_of_date="2026-11-30")
            self.assertEqual(len(q_valid["ephemeral"]), 1)

            # R19: Agent-only compute-policy tactic CANNOT become active
            res = store.record_fact(
                tier="tactic", namespace="restock", entity_type="policy",
                payload_raw={"coverage_weeks": 12}, preconditions="all UK SKUs",
                actor_source="agent_proposal",
            )
            self.assertEqual(res["status"], "pending_confirmation")

            # B16: Unregistered namespace cannot write formal product_fact
            with self.assertRaises(SchemaValidationError):
                store.record_fact(
                    tier="product_fact", namespace="unknown_ns", entity_type="mystery",
                    entity_id="m1", payload_raw={"a": 1},
                )

    def test_s05_r06_r10_authorization_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = self._make_isolated_copy(Path(tmp))

            # R06: Casual phrase rejected for workflow_override
            for phrase in ("行", "好", "先这样", "按新的来", "ok"):
                with self.assertRaises(AuthorizationError):
                    authorize_workflow_override(
                        root=copy, workflow_id="weekly_label", intent="workflow_override",
                        actor_source="trusted_user", user_confirmation_text=phrase,
                        new_definition_summary="红黄绿", repealed_capabilities=["weekly_label_b1_b4_formula"],
                        retained_capabilities=["weekly_label_blank_protection"],
                    )

            # P0-05 / C17: Explicit negation or quoted override token MUST be rejected!
            for bad_phrase in (
                "不要以后都这样",
                "只是引用“以后长期替换”，我没同意",
                "举例：CONFIRM_LONG_TERM_OVERRIDE",
                "我拒绝以后长期替换",
            ):
                with self.assertRaises(AuthorizationError):
                    authorize_workflow_override(
                        root=copy, workflow_id="weekly_label", intent="workflow_override",
                        actor_source="trusted_user", user_confirmation_text=bad_phrase,
                        new_definition_summary="红黄绿", repealed_capabilities=["weekly_label_b1_b4_formula"],
                        retained_capabilities=["weekly_label_blank_protection"],
                    )

            # R10: Agent cannot self-authorize even with explicit token
            with self.assertRaises(AuthorizationError):
                authorize_workflow_override(
                    root=copy, workflow_id="weekly_label", intent="workflow_override",
                    actor_source="agent_proposal", user_confirmation_text="以后长期替换",
                    new_definition_summary="红黄绿", repealed_capabilities=["weekly_label_b1_b4_formula"],
                    retained_capabilities=["weekly_label_blank_protection"],
                )

            # Legit explicit trusted_user override succeeds
            ovr = authorize_workflow_override(
                root=copy, workflow_id="weekly_label", intent="workflow_override",
                actor_source="trusted_user", user_confirmation_text="CONFIRM_LONG_TERM_OVERRIDE 以后长期替换",
                new_definition_summary="改用红黄绿三灯", repealed_capabilities=["weekly_label_b1_b4_formula"],
                retained_capabilities=["weekly_label_blank_protection"],
                deprecated_terms=["B1–B4"],
            )
            self.assertEqual(ovr["new_policy_version"], 2)

    def test_r11_r12_unit_and_meaning_compatibility(self):
        s_old = {"properties": {"weight": {"unit": "kg", "meaning": "actual weight"}}}
        s_unit = {"properties": {"weight": {"unit": "g", "meaning": "actual weight"}}}
        s_mean = {"properties": {"weight": {"unit": "kg", "meaning": "chargeable weight"}}}
        self.assertTrue(check_unit_compatibility(s_old, s_unit))
        self.assertTrue(check_unit_compatibility(s_old, s_mean))
        self.assertEqual(check_unit_compatibility(s_old, s_unit, explicit_converter_fields={"weight"}), [])

    def test_s07_r01_r02_r03_r05_r20_b17_release_gate_and_rollback(self):
        in_stage = os.environ.get("HARNESS_IN_PROMOTE_STAGE") == "1"
        with tempfile.TemporaryDirectory() as tmp:
            copy = self._make_isolated_copy(Path(tmp))

            # R01: Dirty mutable edit detected and healed back to stable release
            router = copy / "ROUTER.md"
            orig_router = router.read_text(encoding="utf-8")
            router.write_text(orig_router + "\n# DIRTY EDIT\n", encoding="utf-8")
            chk = cmd_check_integrity(copy, heal=False)
            self.assertFalse(chk["ok"])
            healed = cmd_check_integrity(copy, heal=True)
            self.assertTrue(healed["ok"] and healed["healed"])
            self.assertEqual(router.read_text(encoding="utf-8"), orig_router)

            # R03: Untracked file slipped into kernel/ caught as integrity failure
            rogue = copy / "kernel" / "rogue.py"
            rogue.write_text("x = 1\n", encoding="utf-8")
            self.assertFalse(cmd_check_integrity(copy, heal=False)["ok"])
            rogue.unlink()
            self.assertTrue(cmd_check_integrity(copy, heal=False)["ok"])

            # R02: tampered protected kernel blocks promotion outright
            cmd_init_candidate(copy, "cand_tamper")
            rogue.write_text("x = 1\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                cmd_promote(copy, "cand_tamper")
            rogue.unlink()

            if in_stage:
                return  # nested promote recursion guard: remaining checks run in the top-level gate only

            # R05: Concurrent stale candidate promotion blocked
            cmd_init_candidate(copy, "cand_a")
            cmd_init_candidate(copy, "cand_b")
            res_a = cmd_promote(copy, "cand_a", new_policy_version=2)
            self.assertEqual(res_a["status"], "promoted")
            self.assertEqual(res_a["impl_version"], "v1.0.1")
            with self.assertRaises(RuntimeError):
                cmd_promote(copy, "cand_b")

            # R20: Rollback refusing silent revert of higher policy_version
            with self.assertRaises(RuntimeError):
                cmd_rollback(copy, target_version="v1.0.0")

            # B17: Compatible policy rollback purges ONLY faulty derived snapshots, keeps human facts
            store = MemoryStore(copy)
            store.record_snapshot(
                product_id="uk_B0H6J67Z82", site="UK", namespace="product",
                payload_raw={"product_id": "uk_B0H6J67Z82", "site": "UK", "observed_date": "2026-12-31", "available_stock_units": 999},
                run_id="bad_run", release_id="v1.0.1", policy_version=2,
            )
            cmd_init_candidate(copy, "cand_c")
            res_c = cmd_promote(copy, "cand_c", new_policy_version=2)
            self.assertEqual(res_c["impl_version"], "v1.0.2")
            store.record_snapshot(
                product_id="uk_B0H6J67Z82", site="UK", namespace="product",
                payload_raw={"product_id": "uk_B0H6J67Z82", "site": "UK", "observed_date": "2026-12-31", "available_stock_units": 777},
                run_id="bad_v2", release_id="v1.0.2", policy_version=2,
            )
            rb = cmd_rollback(copy, target_version="v1.0.1")
            self.assertEqual(rb["purged"]["purged_snapshot_count"], 1)
            q = store.query_active(entity_id="uk_B0H6J67Z82")
            self.assertTrue(any(f["entity_id"] == "uk_B0H6J67Z82" for f in q["product_facts"]))
            self.assertFalse(any(s["release_id"] == "v1.0.2" for s in q["derived_snapshots"]))

    def test_r14_replay_catches_duplicate_headers_and_swapped_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            dup_csv = t / "dup_headers.csv"
            dup_csv.write_text("ASIN,周销,可用库存,可用库存\nA,10,0,80\nB,10,80,0\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "restock_calc.py"), "--no-boot-check", "--no-runtime", "--input", str(dup_csv)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Ambiguous duplicate column header", proc.stdout + proc.stderr)

            # Live replay fixture passes
            rep = run_object_level_replay(TARGET_ROOT)
            self.assertTrue(rep["ok"], rep)

    def test_p0_01_02_03_04_recursive_schema_and_replay_missing(self):
        from kernel.eval_runner import run_object_level_replay
        from kernel.schema_validator import validate_against_schema

        # Recursive array element schema validation rejects [null, 3]
        sp_schema = json.loads((TARGET_ROOT / "contracts" / "sp_ads" / "campaign_plan.v1.schema.json").read_text(encoding="utf-8"))
        with self.assertRaises(SchemaValidationError):
            validate_against_schema({"sku_prefix": "X", "currency": "GBP", "campaigns": [None, 3]}, sp_schema)

        # P1-12 / C30: Empty fixture dir fails closed!
        with tempfile.TemporaryDirectory() as tmp:
            empty_root = Path(tmp) / "empty"
            empty_root.mkdir()
            rep = run_object_level_replay(empty_root)
            self.assertFalse(rep["ok"])

        # P0-01: Invalid product_fact injected directly into events/ cannot enter active facts on rebuild
        with tempfile.TemporaryDirectory() as tmp:
            copy = self._make_isolated_copy(Path(tmp))
            bad_ev = {
                "event_id": "evt_bad_injected_001",
                "event_type": "fact_recorded",
                "timestamp": "2026-12-31T12:00:00+08:00",
                "actor_source": "agent_proposal",
                "payload": {
                    "fact_id": "fact_bad_001",
                    "tier": "product_fact",
                    "namespace": "unknown_ns",
                    "entity_type": "mystery",
                    "entity_id": None,
                    "schema_version": 1,
                    "scope": {},
                    "payload": {"hack": 1},
                    "status": "active",
                },
            }
            (copy / "memory" / "events" / "9999_bad.json").write_text(json.dumps(bad_ev), encoding="utf-8")
            store = MemoryStore(copy)
            res = store.rebuild()
            self.assertEqual(res["conflicts"], 1)
            q = store.query_active(include_all_entities=True, include_all_scopes=True)
            self.assertFalse(any(f["fact_id"] == "fact_bad_001" for f in q["product_facts"]))


if __name__ == "__main__":
    unittest.main()
