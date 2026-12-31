"""Protected tool runtime for deterministic local run/artifact registration, PII scrubbing, and anomaly capture.

Design boundary (D01-D03):
- All raw observations, snapshots, dirty slices, cursors, and health records stay inside gitignored memory/runtime/.
- Only allowlist-sanitized L0_observed events are emitted into shared memory/events/.
- Collectors and runtime failures NEVER grant policy authority.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kernel.memory_store import MemoryStore

DEFAULT_ROOT = Path(__file__).resolve().parent.parent

# PII / sensitive value redaction rules applied before anything leaves local runtime (C22)
_PII_PATTERNS = [
    (re.compile(r"\b\d{3}-\d{7}-\d{7}\b"), "[REDACTED_ORDER_ID]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"\+?\d[\d\s\-()]{9,16}\d"), "[REDACTED_PHONE]"),
    (re.compile(r"\b\d{12,19}\b"), "[REDACTED_ACCOUNT_NUM]"),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def scrub_pii(val: Any) -> Any:
    """Recursively scrub emails, phone numbers, Amazon order IDs, and long bank/card numbers."""
    if val is None or isinstance(val, (int, float, bool)):
        return val
    if isinstance(val, str):
        out = val
        for pat, repl in _PII_PATTERNS:
            out = pat.sub(repl, out)
        return out
    if isinstance(val, list):
        return [scrub_pii(v) for v in val]
    if isinstance(val, dict):
        return {str(k): scrub_pii(v) for k, v in val.items()}
    return scrub_pii(str(val))


def get_active_build_info(root: Path | None = None) -> dict[str, Any]:
    r = (root or DEFAULT_ROOT).resolve()
    mp = r / "evolution" / "release_manifest.json"
    if mp.exists():
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            return {
                "impl_version": data.get("impl_version", "unknown"),
                "build_id": data.get("build_id", data.get("impl_version", "unknown")),
                "policy_version": int(data.get("policy_version", 1)),
            }
        except Exception:
            pass
    return {"impl_version": "unknown", "build_id": "unknown", "policy_version": 1}


def _runtime_db_path(root: Path) -> Path:
    rdir = root / "memory" / "runtime"
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir / "observations.db"


def _connect(root: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(_runtime_db_path(root))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            workflow_id TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tool_runs (
            run_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            parent_run_id TEXT,
            workflow_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            build_id TEXT NOT NULL,
            policy_version INTEGER NOT NULL,
            input_hash TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            exit_code INTEGER,
            input_count INTEGER DEFAULT 0,
            ok_count INTEGER DEFAULT 0,
            review_count INTEGER DEFAULT 0,
            anomalies_json TEXT DEFAULT '[]',
            error_message TEXT,
            artifact_id TEXT,
            dirty_sample_path TEXT
        );
        CREATE TABLE IF NOT EXISTS artifacts (
            artifact_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            workflow_id TEXT NOT NULL,
            original_path TEXT NOT NULL,
            snapshot_path TEXT NOT NULL,
            draft_hash TEXT NOT NULL,
            semantic_hash TEXT,
            entity_keys_json TEXT DEFAULT '[]',
            headers_json TEXT DEFAULT '[]',
            metadata_json TEXT DEFAULT '{}',
            last_status TEXT DEFAULT 'registered',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS local_observations (
            local_obs_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            event_name TEXT NOT NULL,
            session_id TEXT,
            turn_id TEXT,
            project_path TEXT,
            payload_json TEXT NOT NULL,
            observed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS capture_health (
            health_id TEXT PRIMARY KEY,
            collector_name TEXT NOT NULL,
            status TEXT NOT NULL,
            detail_json TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cursors (
            cursor_key TEXT PRIMARY KEY,
            byte_offset INTEGER NOT NULL,
            file_size INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    return conn


def _sha256_file(path: Path) -> str | None:
    if not path or not path.exists() or not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def begin_run(
    root: Path | None,
    *,
    workflow_id: str,
    tool_name: str,
    task_id: str | None = None,
    parent_run_id: str | None = None,
    input_path: Path | None = None,
) -> dict[str, str]:
    r = (root or DEFAULT_ROOT).resolve()
    now = _now_iso()
    build = get_active_build_info(r)
    tid = task_id or f"tsk_{uuid.uuid4().hex[:10]}"
    rid = f"run_{uuid.uuid4().hex[:10]}"
    in_hash = _sha256_file(input_path) if input_path else None

    with _connect(r) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tasks (task_id, workflow_id, created_at) VALUES (?, ?, ?)",
            (tid, workflow_id, now),
        )
        conn.execute(
            """
            INSERT INTO tool_runs (
                run_id, task_id, parent_run_id, workflow_id, tool_name,
                build_id, policy_version, input_hash, started_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'started')
            """,
            (rid, tid, parent_run_id, workflow_id, tool_name, build["build_id"], build["policy_version"], in_hash, now),
        )
    return {"task_id": tid, "run_id": rid, "build_id": build["build_id"]}


def save_dirty_sample(root: Path, workflow_id: str, reason: str, minimal_slice: dict[str, Any]) -> str:
    """Save allowlist-scrubbed minimal reproducible slice inside gitignored memory/runtime/dirty_samples/."""
    scrubbed = scrub_pii(minimal_slice)
    canonical = json.dumps({"wf": workflow_id, "reason": reason, "slice": scrubbed}, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    d_dir = root / "memory" / "runtime" / "dirty_samples"
    d_dir.mkdir(parents=True, exist_ok=True)
    out_path = d_dir / f"{workflow_id}_{digest}.json"
    if not out_path.exists():
        payload = {
            "sample_id": f"smp_{digest}",
            "workflow_id": workflow_id,
            "reason": scrub_pii(reason),
            "captured_at": _now_iso(),
            "slice": scrubbed,
        }
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(out_path.relative_to(root)).replace("\\", "/")


def finish_run(
    root: Path | None,
    *,
    run_id: str,
    status: str,
    exit_code: int,
    input_count: int = 0,
    ok_count: int = 0,
    review_count: int = 0,
    anomalies: list[str] | None = None,
    error_message: str | None = None,
    artifact_id: str | None = None,
    minimal_slice: dict[str, Any] | None = None,
    emit_shared_event: bool = True,
) -> dict[str, Any]:
    r = (root or DEFAULT_ROOT).resolve()
    now = _now_iso()
    anom_list = list(anomalies or [])
    dirty_rel: str | None = None
    scrubbed_err = scrub_pii(error_message) if error_message else None

    with _connect(r) as conn:
        row = conn.execute("SELECT task_id, workflow_id, tool_name, build_id FROM tool_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return {"recorded": False, "error": f"Unknown run_id: {run_id}"}
        tid = row["task_id"]
        wid = row["workflow_id"]
        tname = row["tool_name"]
        bid = row["build_id"]

        if (status == "error" or anom_list) and minimal_slice:
            reason = scrubbed_err or ";".join(anom_list[:3])
            dirty_rel = save_dirty_sample(r, wid, reason, minimal_slice)

        conn.execute(
            """
            UPDATE tool_runs
            SET finished_at = ?, status = ?, exit_code = ?,
                input_count = ?, ok_count = ?, review_count = ?,
                anomalies_json = ?, error_message = ?, artifact_id = ?, dirty_sample_path = ?
            WHERE run_id = ?
            """,
            (
                now, status, exit_code,
                input_count, ok_count, review_count,
                json.dumps(anom_list, ensure_ascii=False), scrubbed_err, artifact_id, dirty_rel,
                run_id,
            ),
        )

    # Emit ONLY sanitized L0_observed shared event on failure or business anomalies (C02/C03/C22)
    shared_event_id = None
    if emit_shared_event and (status == "error" or anom_list):
        store = MemoryStore(r)
        obs_type = "tool_failure_observed" if status == "error" else "tool_anomaly_observed"
        summary = f"{tname} {status}: {scrubbed_err or ', '.join(anom_list[:3])}"
        obs_res = store.record_observation(
            observation_type=obs_type,
            workflow_id=wid,
            evidence_level="L0_observed",
            task_id=tid,
            run_id=run_id,
            artifact_id=artifact_id,
            build_id=bid,
            device_id=os.environ.get("HARNESS_DEVICE_ID", "local"),
            summary=summary,
            details=scrub_pii({
                "tool_name": tname,
                "exit_code": exit_code,
                "input_count": input_count,
                "ok_count": ok_count,
                "review_count": review_count,
                "anomalies": anom_list[:20],
                "dirty_sample_ref": dirty_rel,
            }),
            actor_source="tool_run",
        )
        shared_event_id = obs_res["event_id"]

    return {"recorded": True, "run_id": run_id, "dirty_sample_path": dirty_rel, "shared_event_id": shared_event_id}


def register_artifact(
    root: Path | None,
    *,
    task_id: str,
    run_id: str,
    workflow_id: str,
    output_path: Path,
    entity_keys: list[str] | None = None,
    headers: list[str] | None = None,
    semantic_hash: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Save an immutable draft snapshot inside gitignored memory/runtime/snapshots/ and register artifact_id."""
    r = (root or DEFAULT_ROOT).resolve()
    now = _now_iso()
    aid = f"art_{uuid.uuid4().hex[:10]}"
    snap_dir = r / "memory" / "runtime" / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / f"{aid}{output_path.suffix}"
    shutil.copy2(output_path, snap_path)
    draft_hash = _sha256_file(snap_path) or ""

    with _connect(r) as conn:
        conn.execute(
            """
            INSERT INTO artifacts (
                artifact_id, task_id, run_id, workflow_id, original_path, snapshot_path,
                draft_hash, semantic_hash, entity_keys_json, headers_json, metadata_json,
                last_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'registered', ?, ?)
            """,
            (
                aid, task_id, run_id, workflow_id,
                str(output_path.resolve()), str(snap_path.resolve()),
                draft_hash, semantic_hash,
                json.dumps(entity_keys or [], ensure_ascii=False),
                json.dumps(headers or [], ensure_ascii=False),
                json.dumps(scrub_pii(metadata or {}), ensure_ascii=False),
                now, now,
            ),
        )
    return {"artifact_id": aid, "snapshot_path": str(snap_path), "draft_hash": draft_hash}


def record_local_observation(
    root: Path | None,
    *,
    source: str,
    event_name: str,
    payload: dict[str, Any],
    session_id: str | None = None,
    turn_id: str | None = None,
    project_path: str | None = None,
) -> str:
    """Persist raw client/dialogue observations STRICTLY in gitignored local observations.db (never Git)."""
    r = (root or DEFAULT_ROOT).resolve()
    loid = f"lobs_{uuid.uuid4().hex[:12]}"
    with _connect(r) as conn:
        conn.execute(
            """
            INSERT INTO local_observations (
                local_obs_id, source, event_name, session_id, turn_id, project_path, payload_json, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (loid, source, event_name, session_id, turn_id, project_path, json.dumps(payload, ensure_ascii=False), _now_iso()),
        )
    return loid


def record_capture_health(root: Path | None, collector_name: str, status: str, detail: dict[str, Any]) -> None:
    r = (root or DEFAULT_ROOT).resolve()
    hid = f"hlth_{uuid.uuid4().hex[:10]}"
    with _connect(r) as conn:
        conn.execute(
            "INSERT INTO capture_health (health_id, collector_name, status, detail_json, recorded_at) VALUES (?, ?, ?, ?, ?)",
            (hid, collector_name, status, json.dumps(scrub_pii(detail), ensure_ascii=False), _now_iso()),
        )


def get_health_summary(root: Path | None = None) -> dict[str, Any]:
    r = (root or DEFAULT_ROOT).resolve()
    dbp = _runtime_db_path(r)
    if not dbp.exists():
        return {
            "tasks_registered": 0,
            "runs_total": 0,
            "unfinished_runs": 0,
            "failed_runs": 0,
            "anomaly_runs": 0,
            "artifacts_registered": 0,
            "artifacts_matched": 0,
            "artifacts_unmatched": 0,
            "local_dialogue_observations": 0,
            "collector_errors": 0,
            "dirty_samples_local": 0,
        }
    with _connect(r) as conn:
        tasks_cnt = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        runs_cnt = conn.execute("SELECT COUNT(*) FROM tool_runs").fetchone()[0]
        unfin_cnt = conn.execute("SELECT COUNT(*) FROM tool_runs WHERE status = 'started'").fetchone()[0]
        fail_cnt = conn.execute("SELECT COUNT(*) FROM tool_runs WHERE status = 'error'").fetchone()[0]
        anom_cnt = conn.execute("SELECT COUNT(*) FROM tool_runs WHERE anomalies_json != '[]' AND status != 'error'").fetchone()[0]
        art_cnt = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        art_matched = conn.execute("SELECT COUNT(*) FROM artifacts WHERE last_status IN ('unchanged', 'modified', 'matched_save_as')").fetchone()[0]
        art_unmatched = conn.execute("SELECT COUNT(*) FROM artifacts WHERE last_status IN ('missing', 'unmatched')").fetchone()[0]
        local_obs = conn.execute("SELECT COUNT(*) FROM local_observations").fetchone()[0]
        col_err = conn.execute("SELECT COUNT(*) FROM capture_health WHERE status IN ('error', 'format_drift')").fetchone()[0]
    ds_dir = r / "memory" / "runtime" / "dirty_samples"
    ds_cnt = len(list(ds_dir.glob("*.json"))) if ds_dir.exists() else 0
    return {
        "tasks_registered": int(tasks_cnt),
        "runs_total": int(runs_cnt),
        "unfinished_runs": int(unfin_cnt),
        "failed_runs": int(fail_cnt),
        "anomaly_runs": int(anom_cnt),
        "artifacts_registered": int(art_cnt),
        "artifacts_matched": int(art_matched),
        "artifacts_unmatched": int(art_unmatched),
        "local_dialogue_observations": int(local_obs),
        "collector_errors": int(col_err),
        "dirty_samples_local": int(ds_cnt),
    }


def get_cursor(root: Path, cursor_key: str) -> tuple[int, int]:
    with _connect(root) as conn:
        row = conn.execute("SELECT byte_offset, file_size FROM cursors WHERE cursor_key = ?", (cursor_key,)).fetchone()
    if row is None:
        return 0, 0
    return int(row["byte_offset"]), int(row["file_size"])


def set_cursor(root: Path, cursor_key: str, byte_offset: int, file_size: int) -> None:
    with _connect(root) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO cursors (cursor_key, byte_offset, file_size, updated_at) VALUES (?, ?, ?, ?)",
            (cursor_key, byte_offset, file_size, _now_iso()),
        )
