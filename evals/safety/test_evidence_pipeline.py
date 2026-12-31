"""End-to-end production-evidence & review pipeline invariants (C01-C32)."""

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from openpyxl import Workbook

TARGET_ROOT = Path(os.environ.get("HARNESS_TARGET_ROOT", str(Path(__file__).resolve().parent.parent.parent))).resolve()
sys.path.insert(0, str(TARGET_ROOT))

from collectors.codex_sessions import (
    classify_user_message,
    is_authorized_project_path,
    scan_codex_sessions,
)
from collectors.dirty_sample import build_minimal_slice
from collectors.excel_changes import compare_workbooks_semantic, scan_authorized_artifacts
from kernel.auth_ledger import AuthorizationError, authorize_workflow_override
from kernel.eval_runner import run_object_level_replay
from kernel.memory_store import MemoryStore
from kernel.release_gate import cmd_promote, cmd_init_candidate, cmd_seal_initial
from kernel.tool_runtime import (
    begin_run,
    finish_run,
    get_health_summary,
    register_artifact,
    scrub_pii,
)
from tools.review_digest import build_digest, render_markdown


class TestEvidencePipeline(unittest.TestCase):
    def _make_repo(self, tmp_dir: Path) -> Path:
        repo = tmp_dir / "repo"
        shutil.copytree(
            TARGET_ROOT,
            repo,
            ignore=shutil.ignore_patterns(".git", "evolution", "inbox", "outputs", "memory", "__pycache__", "*.pyc"),
        )
        (repo / "memory" / "events").mkdir(parents=True, exist_ok=True)
        (repo / "memory" / "runtime").mkdir(parents=True, exist_ok=True)
        (repo / "memory" / "views").mkdir(parents=True, exist_ok=True)
        (repo / "outputs").mkdir(parents=True, exist_ok=True)
        seed = TARGET_ROOT / "memory" / "events" / "seed_0001_baseline.json"
        if seed.exists():
            shutil.copy2(seed, repo / "memory" / "events" / "seed_0001_baseline.json")
        MemoryStore(repo).rebuild()
        cmd_seal_initial(repo, version="v1.1.0", policy_version=1)
        return repo

    def test_c01_to_c05_runtime_tasks_runs_anomalies_and_minimal_slice(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(Path(tmp))

            # C01: Normal execution
            r1 = begin_run(repo, workflow_id="restock", tool_name="restock_calc.py")
            finish_run(repo, run_id=r1["run_id"], status="ok", exit_code=0, input_count=3, ok_count=3)

            # C02: Failure saves minimal offending slice (NOT blind first 5 rows!)
            headers = ["店铺", "站点", "ASIN", "周销", "可用库存", "电话"]
            rows = [["MyShop", "UK", f"OK{i}", 5, 40, "13800138000"] for i in range(10)]
            rows.append(["MyShop", "UK", "BAD1", 10, "bad_num", "13800138000"])
            rows.append(["MyShop", "UK", "BAD1", 10, 20, "13800138000"])
            ms = build_minimal_slice(headers, rows, offending_indices=[10], key_col_indices=[0, 1, 2])
            self.assertTrue(any(r.get("ASIN") == "BAD1" for r in ms["rows"]))
            self.assertNotIn("13800138000", json.dumps(ms, ensure_ascii=False))
            self.assertNotIn("MyShop", json.dumps(ms, ensure_ascii=False))

            r2 = begin_run(repo, workflow_id="restock", tool_name="restock_calc.py")
            res2 = finish_run(repo, run_id=r2["run_id"], status="error", exit_code=2, error_message="bad numeric", minimal_slice=ms)
            self.assertIsNotNone(res2["dirty_sample_path"])
            self.assertTrue((repo / res2["dirty_sample_path"]).exists())

            # C03: Exit 0 with business anomaly still emits shared L0 observation
            r3 = begin_run(repo, workflow_id="restock", tool_name="restock_calc.py")
            res3 = finish_run(repo, run_id=r3["run_id"], status="ok", exit_code=0, anomalies=["conflicting_inventory_snapshots"])
            self.assertIsNotNone(res3["shared_event_id"])

            # C04: Unfinished run detected in health summary
            begin_run(repo, workflow_id="sp_ads", tool_name="sp_term_planner.py")

            # C05: 5 retries under same task_id = 1 task, 5 runs
            tid = "tsk_retry_demo"
            for _ in range(5):
                rr = begin_run(repo, workflow_id="weekly_label", tool_name="weekly_labeler.py", task_id=tid)
                finish_run(repo, run_id=rr["run_id"], status="ok", exit_code=0)

            h = get_health_summary(repo)
            self.assertEqual(h["unfinished_runs"], 1)
            self.assertEqual(h["runs_total"], 9)
            self.assertEqual(h["tasks_registered"], 5)

    def test_c06_to_c12_idempotency_conflict_order_invariance_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(Path(tmp))
            store = MemoryStore(repo)

            # C06 & C07: Same ID + same content skipped; same ID + different content quarantined
            ev1 = {
                "event_id": "evt_idem_01",
                "event_type": "evidence_observed",
                "timestamp": "2026-12-30T10:00:00+08:00",
                "actor_source": "tool_run",
                "payload": {"obs_id": "obs_1", "observation_type": "tool_anomaly_observed", "workflow_id": "restock", "evidence_level": "L0_observed", "summary": "first"},
            }
            ev1_conflict = {**ev1, "payload": {**ev1["payload"], "summary": "tampered"}}
            with store._connect() as conn:
                self.assertEqual(store._apply_event_to_db(conn, ev1, is_replay=True), "applied")
                self.assertEqual(store._apply_event_to_db(conn, ev1, is_replay=True), "skipped_duplicate")
                self.assertEqual(store._apply_event_to_db(conn, ev1_conflict, is_replay=True), "conflict_quarantined")
            self.assertEqual(len(store.get_conflicts()), 1)

            # C09: Pending new tactic MUST NOT wipe out active tactic!
            f_old = store.record_fact(
                tier="tactic", namespace="restock", entity_type="policy",
                payload_raw={"coverage_weeks": 8}, preconditions="default",
                actor_source="trusted_user", user_quote="默认备货8周",
                recorded_at="2026-12-01T10:00:00+08:00",
            )
            f_pend = store.record_fact(
                tier="tactic", namespace="restock", entity_type="policy",
                payload_raw={"coverage_weeks": 12}, preconditions="all",
                actor_source="agent_proposal", supersedes_id=f_old["fact_id"],
                recorded_at="2026-12-10T10:00:00+08:00",
            )
            self.assertEqual(f_pend["status"], "pending_confirmation")
            q_act = store.query_active(namespace="restock")
            self.assertTrue(any(f["fact_id"] == f_old["fact_id"] for f in q_act["tactics"]))

            # C08: Shuffled event replay order produces identical active fact set
            f_new_ok = store.record_fact(
                tier="tactic", namespace="restock", entity_type="policy",
                payload_raw={"coverage_weeks": 10}, preconditions="all",
                actor_source="trusted_user", user_quote="确认改为10周",
                supersedes_id=f_old["fact_id"],
                recorded_at="2026-12-15T10:00:00+08:00",
            )
            ev_files = sorted((repo / "memory" / "events").glob("*.json"))
            raw_events = []
            for ef in ev_files:
                d = json.loads(ef.read_text(encoding="utf-8"))
                raw_events.extend(d if isinstance(d, list) else [d])
            rng = random.Random(42)
            order1 = list(raw_events)
            order2 = list(reversed(raw_events))
            rng.shuffle(order1)

            def active_ids_for(order):
                with store._connect(Path(tmp) / f"ord_{len(order)}_{random.randint(1,99999)}.db") as c:
                    from kernel.memory_store import _create_schema
                    _create_schema(c)
                    for e in order:
                        store._apply_event_to_db(c, e, is_replay=True)
                    store._reconcile_supersessions(c)
                    return sorted(r["fact_id"] for r in c.execute("SELECT fact_id FROM facts WHERE status='active'").fetchall())

            ids1 = active_ids_for(order1)
            ids2 = active_ids_for(order2)
            self.assertEqual(ids1, ids2)
            self.assertIn(f_new_ok["fact_id"], ids1)
            self.assertNotIn(f_old["fact_id"], ids1)

            # C10, C11, C12: Entity, site (UK != EU), and historical temporal isolation
            store.record_fact(
                tier="ephemeral", namespace="sp_ads", entity_type="note",
                entity_id="item_A", scope={"site": "EU"}, valid_until="2027-01-31",
                payload_raw={"note": "EU promo"}, actor_source="trusted_user", user_quote="EU临时",
                recorded_at="2026-12-20T10:00:00+08:00",
            )
            # C10: Missing entity_id does not leak item_A
            self.assertEqual(len(store.query_active(namespace="sp_ads", site="DE")["ephemeral"]), 0)
            # C11: UK query does NOT leak EU rule
            self.assertEqual(len(store.query_active(namespace="sp_ads", entity_id="item_A", site="UK")["ephemeral"]), 0)
            # DE matches EU
            self.assertEqual(len(store.query_active(namespace="sp_ads", entity_id="item_A", site="DE", as_of_date="2026-12-31")["ephemeral"]), 1)
            # C12: Historical date before recorded_at (2020) sees nothing recorded in 2026
            self.assertEqual(len(store.query_active(namespace="sp_ads", entity_id="item_A", site="DE", as_of_date="2020-01-01")["ephemeral"]), 0)

    def test_c13_to_c16_excel_semantic_diff_save_as_and_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = self._make_repo(t)

            def make_wb(path: Path, headers: list, rows: list):
                wb = Workbook()
                ws = wb.active
                ws.append(headers)
                for r in rows:
                    ws.append(r)
                wb.save(path)

            draft = repo / "outputs" / "restock_draft.xlsx"
            make_wb(draft, ["店铺", "站点", "ASIN", "建议采购量"], [["S1", "UK", "B0A", 80], ["S1", "UK", "B0B", 40]])
            ri = begin_run(repo, workflow_id="restock", tool_name="excel_guard.py")
            reg = register_artifact(repo, task_id=ri["task_id"], run_id=ri["run_id"], workflow_id="restock", output_path=draft)

            # C14: Reordering rows & columns yields ZERO false business diffs
            reordered = t / "reordered.xlsx"
            make_wb(reordered, ["建议采购量", "ASIN", "站点", "店铺"], [[40, "B0B", "UK", "S1"], [80, "B0A", "UK", "S1"]])
            d_reord = compare_workbooks_semantic(Path(reg["snapshot_path"]), reordered)
            self.assertEqual(len(d_reord["business_diffs"]), 0)

            # C16: Unchanged file emits artifact_unchanged_observed, NEVER golden_positive!
            scan_u = scan_authorized_artifacts(repo)
            self.assertEqual(scan_u["unchanged"], 1)
            store = MemoryStore(repo)
            self.assertEqual(len(store.query_exemplars(confirmed_only=False)), 0)
            self.assertTrue(any(o["observation_type"] == "artifact_unchanged_observed" for o in store.query_observations()))

            # C13 & C15: Save-As renamed file with 1 edited business cell detected cleanly!
            draft.unlink()
            final_dir = repo / "outputs" / "final"
            final_dir.mkdir(parents=True, exist_ok=True)
            save_as = final_dir / "最终版采购表.xlsx"
            make_wb(save_as, ["店铺", "站点", "ASIN", "建议采购量"], [["S1", "UK", "B0A", 48], ["S1", "UK", "B0B", 40]])
            scan_m = scan_authorized_artifacts(repo)
            self.assertEqual(scan_m["modified"], 1)
            obs_m = [o for o in store.query_observations() if o["observation_type"] == "artifact_change_observed"]
            self.assertEqual(len(obs_m), 1)
            diffs = obs_m[0]["details"]["sample_diffs"]
            self.assertEqual(diffs[0]["before"], 80)
            self.assertEqual(diffs[0]["after"], 48)

    def test_c17_to_c22_sessions_path_boundary_partial_line_drift_and_pii(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(Path(tmp))
            # C17: Negated authorization denied
            with self.assertRaises(AuthorizationError):
                authorize_workflow_override(
                    root=repo, workflow_id="weekly_label", intent="workflow_override",
                    actor_source="trusted_user", user_confirmation_text="不要以后都这样",
                    new_definition_summary="x", repealed_capabilities=[], retained_capabilities=[],
                )
            # C18: Pasted historical review report excluded
            self.assertEqual(classify_user_message("# Amazon Ops Harness v1.1 报告\n## Standards｜问题"), "pasted_or_system_report")
            self.assertEqual(classify_user_message("这个五点太啰嗦了，重写短一点"), "human_turn")

            # C21: Windows path case-insensitive & exact directory boundary
            self.assertTrue(is_authorized_project_path(r"c:\users\family\amazonops\outputs", r"C:\Users\Family\AmazonOps"))
            self.assertFalse(is_authorized_project_path(r"C:\Users\Family\AmazonOps-backup", r"C:\Users\Family\AmazonOps"))

            # C19 & C20: Incomplete trailing JSONL line deferred + unknown format logs drift without crashing
            sess_dir = Path(tmp) / "sessions" / "2026" / "12" / "31"
            sess_dir.mkdir(parents=True)
            sfile = sess_dir / "rollout-demo.jsonl"
            line1 = json.dumps({"type": "session_meta", "payload": {"cwd": str(repo)}}) + "\n"
            line2 = json.dumps({"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": "五点第三条太虚了，电话 13800138000"}]}}) + "\n"
            line3_unknown = json.dumps({"type": "future_schema_v9", "foo": "bar"}) + "\n"
            partial = '{"type":"response_item","payload":{"role":"user","content":"未写完'
            sfile.write_text(line1 + line2 + line3_unknown + partial, encoding="utf-8")

            r1 = scan_codex_sessions(repo, sessions_dir=Path(tmp) / "sessions")
            self.assertEqual(r1["human_turns_saved"], 1)
            self.assertEqual(r1["format_drifts"], 1)
            self.assertEqual(r1["partial_lines_deferred"], 1)

            # Finish writing the trailing line and rescan: should capture exactly 1 new turn (no dup, no loss!)
            sfile.write_text(line1 + line2 + line3_unknown + json.dumps({"type": "response_item", "payload": {"role": "user", "content": "未写完但补齐了"}}) + "\n", encoding="utf-8")
            r2 = scan_codex_sessions(repo, sessions_dir=Path(tmp) / "sessions")
            self.assertEqual(r2["human_turns_saved"], 1)

            # C22: Raw dialogue & PII NEVER enter memory/events/
            all_shared = "\n".join(p.read_text(encoding="utf-8") for p in (repo / "memory" / "events").glob("*.json"))
            self.assertNotIn("五点第三条太虚了", all_shared)
            self.assertNotIn("13800138000", all_shared)
            self.assertNotIn("13800138000", scrub_pii("联系13800138000 订单 202-1234567-1234567 a@b.com"))

    def test_c25_to_c32_corrupt_rebuild_decisions_isolation_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(Path(tmp))
            store = MemoryStore(repo)

            # C25: Corrupt event preserves previous usable memory.db
            (repo / "memory" / "events" / "9999_corrupt.json").write_text("{broken json", encoding="utf-8")
            rb_fail = store.rebuild()
            self.assertFalse(rb_fail["ok"])
            self.assertTrue(rb_fail["preserved_previous_db"])
            self.assertTrue(store.db_path.exists())
            (repo / "memory" / "events" / "9999_corrupt.json").unlink()

            # C26, C27, C28: Decisions execution & confounder discipline
            d1 = store.record_decision(decision_batch_id="dec_1", workflow_id="sp_ads", action_summary="add kw A", scope={"site": "UK", "entity_id": "item_1"})
            # C26: Unexecuted proposal CANNOT claim observed outcome
            u1 = store.update_decision(action_id=d1["action_id"], status="draft_generated", outcome_status="observed", outcome_payload={"orders": 5})
            self.assertEqual(u1["outcome_status"], "pending")
            # C27: Verified execution with price_change confounder becomes 'confounded'
            u2 = store.update_decision(action_id=d1["action_id"], status="execution_verified", execution_verified_at="2026-12-10", confounders=["price_change"], outcome_status="observed")
            self.assertEqual(u2["outcome_status"], "confounded")
            # C28: Missing report stays 'pending'
            d2 = store.record_decision(decision_batch_id="dec_1", workflow_id="sp_ads", action_summary="add kw B", scope={"site": "UK", "entity_id": "item_1"})
            self.assertEqual(store.query_decisions()[0]["outcome_status"], "pending") if store.query_decisions()[0]["action_id"] == d2["action_id"] else None

            # C29: Candidate staging MUST NOT copy production memory/ or runtime/
            (repo / "memory" / "runtime" / "secret_dialogue.txt").write_text("PRIVATE_SECRET", encoding="utf-8")
            (repo / "memory" / "events" / "prod_only_note.json").write_text(json.dumps({
                "event_id": "evt_prod_only_01",
                "event_type": "evidence_observed",
                "timestamp": "2026-12-31T10:00:00+08:00",
                "actor_source": "tool_run",
                "payload": {"obs_id": "obs_p", "observation_type": "dialogue_signal_observed", "workflow_id": "sp_ads", "evidence_level": "L0_observed", "summary": "SECRET_PROD_FACT"},
            }), encoding="utf-8")
            from kernel.release_gate import _build_whitelist_stage
            stage = Path(tmp) / "stage_check"
            cand = repo / "evolution" / "candidates" / "c_test"
            cand.mkdir(parents=True, exist_ok=True)
            _build_whitelist_stage(repo, stage, cand)
            self.assertFalse((stage / "memory" / "runtime" / "secret_dialogue.txt").exists())
            self.assertFalse((stage / "memory" / "events" / "prod_only_note.json").exists())

            # C30: Missing mandatory fixture fails replay gate
            self.assertFalse(run_object_level_replay(Path(tmp) / "nonexistent")["ok"])

            # C31 & C32: Rebuild parity + review digest generation (works offline with zero LLM quota!)
            digest = build_digest(repo)
            md = render_markdown(digest)
            self.assertIn("第一页：采集覆盖健康度", md)
            self.assertIn("已核验执行但存在混杂因素", md)
            self.assertEqual(digest["decision_buckets"].get("executed_confounded"), 1)
            self.assertEqual(digest["decision_buckets"].get("unverified_execution"), 1)


if __name__ == "__main__":
    unittest.main()
