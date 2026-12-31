#!/usr/bin/env python3
"""Unified contract-validated memory store backed by atomic append-only event JSON files + rebuildable SQLite.

Fixes & Guarantees (v1.0.2 + v1.1):
- P0-01: Single validation path for both live writes and replay (invalid events quarantined, never enter facts).
- P0-02: Canonical content_hash idempotency (same ID+hash skipped; same ID+diff hash quarantined in event_conflicts).
- P0-03: Order-independent replay; unconfirmed (pending_confirmation) facts NEVER supersede active facts.
- P0-04: Strict scope filtering (namespace, store, site UK!=EU, entity_id, stage_tag, as_of recorded_at bound).
- C25: Atomic rebuild into temp DB; if any event file is corrupt, preserves previous usable memory.db.
- Unified v1.1 domains: Facts, Exemplars (explicit evidence_level), Observations (L0/L1), Decisions (separate execution & outcome).
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.schema_validator import (
    DuplicateJsonKeyError,
    SchemaValidationError,
    loads_strict_json,
    validate_against_schema,
)

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
COMPUTE_POLICY_NAMESPACES = {"sp-ads", "sp_ads", "restock", "selection", "weekly-label", "weekly_label"}
VALID_TIERS = {"product_fact", "ephemeral", "tactic", "wisdom", "explore_scratch"}
VALID_ACTORS = {"trusted_user", "system_seed", "agent_proposal", "tool_run", "collector"}
VALID_EXEMPLAR_KINDS = {"golden_positive", "anti_example", "rejected_candidate"}
VALID_EXEMPLAR_LEVELS = {"observed_unchanged", "candidate", "confirmed"}
VALID_REJECTION_SCOPES = {"this_time", "temporary", "conditional", "permanent_rule"}
VALID_DECISION_STATUSES = {"draft_generated", "delivered", "confirmed", "modified", "rejected", "unknown", "execution_verified"}
VALID_OUTCOME_STATUSES = {"pending", "observed", "confounded", "insufficient_data"}


def _now_parts() -> tuple[str, str]:
    now = datetime.now(timezone.utc).astimezone()
    return now.isoformat(timespec="seconds"), now.strftime("%Y%m%dT%H%M%S")


def _today_str() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def compute_content_hash(event_type: str, actor_source: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"event_type": event_type, "actor_source": actor_source, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite append-only event file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
    try:
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            actor_source TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS event_conflicts (
            conflict_id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            existing_hash TEXT,
            incoming_hash TEXT,
            raw_json TEXT NOT NULL,
            detected_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS facts (
            fact_id TEXT PRIMARY KEY,
            tier TEXT NOT NULL,
            namespace TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT,
            schema_version INTEGER NOT NULL,
            scope_json TEXT NOT NULL,
            stage_tag TEXT,
            payload_json TEXT NOT NULL,
            base_status TEXT NOT NULL,
            status TEXT NOT NULL,
            preconditions TEXT,
            falsification_condition TEXT,
            valid_until TEXT,
            confirmed_by_event_id TEXT,
            source_event_id TEXT NOT NULL,
            supersedes_id TEXT,
            release_id TEXT,
            recorded_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS derived_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            product_id TEXT NOT NULL,
            site TEXT NOT NULL,
            namespace TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            run_id TEXT NOT NULL,
            release_id TEXT NOT NULL,
            policy_version INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS entity_links (
            link_id TEXT PRIMARY KEY,
            from_namespace TEXT NOT NULL,
            from_id TEXT NOT NULL,
            relation TEXT NOT NULL,
            to_namespace TEXT NOT NULL,
            to_id TEXT NOT NULL,
            source_event_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS observations (
            obs_id TEXT PRIMARY KEY,
            observation_type TEXT NOT NULL,
            workflow_id TEXT NOT NULL,
            evidence_level TEXT NOT NULL,
            task_id TEXT,
            run_id TEXT,
            artifact_id TEXT,
            decision_id TEXT,
            build_id TEXT,
            device_id TEXT,
            scope_json TEXT NOT NULL,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL,
            source_event_id TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS exemplars (
            exemplar_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            workflow_id TEXT NOT NULL,
            evidence_level TEXT NOT NULL,
            scope_json TEXT NOT NULL,
            title TEXT NOT NULL,
            content_json TEXT NOT NULL,
            reason TEXT,
            rejection_scope TEXT,
            valid_until TEXT,
            status TEXT NOT NULL,
            source_event_id TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS decisions (
            action_id TEXT PRIMARY KEY,
            decision_batch_id TEXT NOT NULL,
            workflow_id TEXT NOT NULL,
            build_id TEXT,
            scope_json TEXT NOT NULL,
            action_summary TEXT NOT NULL,
            status TEXT NOT NULL,
            execution_verified_at TEXT,
            confounders_json TEXT NOT NULL,
            outcome_status TEXT NOT NULL,
            outcome_payload_json TEXT NOT NULL,
            source_event_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )


def _site_matches(fact_site: str | None, query_site: str | None, include_all_scopes: bool) -> bool:
    norm_f = (fact_site or "").strip().upper()
    if query_site is None:
        if include_all_scopes:
            return True
        # Missing query site dimension must NOT pull site-restricted records (P0-04 / C11)
        return norm_f in ("", "ALL")
    norm_q = query_site.strip().upper()
    if norm_f in ("", "ALL"):
        return True
    if norm_q == "UK":
        # UK MUST NEVER match EU-scoped policies (P0-04 / C11)
        return norm_f == "UK"
    if norm_q in {"DE", "FR", "IT", "ES"}:
        return norm_f in (norm_q, "EU")
    return norm_f == norm_q


class MemoryStore:
    def __init__(self, root: Path | None = None):
        self.root = (root or DEFAULT_ROOT).resolve()
        self.events_dir = self.root / "memory" / "events"
        self.runtime_dir = self.root / "memory" / "runtime"
        self.views_dir = self.root / "memory" / "views"
        self.contracts_dir = self.root / "contracts"
        self.db_path = self.runtime_dir / "memory.db"
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.views_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self, db_path: Path | None = None) -> sqlite3.Connection:
        conn = sqlite3.connect(db_path or self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            _create_schema(conn)
            # Lightweight migration for existing v1.0.1 local memory.db
            cols_events = {r["name"] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
            if "content_hash" not in cols_events:
                conn.execute("ALTER TABLE events ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''")
            cols_facts = {r["name"] for r in conn.execute("PRAGMA table_info(facts)").fetchall()}
            if "stage_tag" not in cols_facts:
                conn.execute("ALTER TABLE facts ADD COLUMN stage_tag TEXT")
            if "base_status" not in cols_facts:
                conn.execute("ALTER TABLE facts ADD COLUMN base_status TEXT NOT NULL DEFAULT 'active'")
                conn.execute("UPDATE facts SET base_status = status")

    def _write_event_file(
        self,
        event_type: str,
        actor_source: str,
        payload: dict[str, Any],
        event_id: str | None = None,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        ts, stamp = _now_parts()
        use_ts = timestamp or ts
        eid = event_id or f"evt_{stamp}_{uuid.uuid4().hex[:8]}"
        event = {
            "event_id": eid,
            "event_type": event_type,
            "timestamp": use_ts,
            "actor_source": actor_source,
            "payload": payload,
        }
        fname = f"{stamp}_{eid.split('_')[-1]}_{uuid.uuid4().hex[:4]}_{event_type}.json"
        out_path = self.events_dir / fname
        _atomic_write_json(out_path, event)
        return event

    def load_contract(self, namespace: str, entity_type: str, schema_version: int) -> dict[str, Any] | None:
        path = self.contracts_dir / namespace / f"{entity_type}.v{schema_version}.schema.json"
        if not path.exists():
            return None
        return loads_strict_json(path.read_text(encoding="utf-8"))

    def _check_trusted_actor(self, conn: sqlite3.Connection, event_id: str | None) -> bool:
        if not event_id:
            return False
        row = conn.execute("SELECT actor_source FROM events WHERE event_id = ?", (event_id,)).fetchone()
        return bool(row and row["actor_source"] in ("trusted_user", "system_seed"))

    def _validate_fact_payload(
        self,
        payload: dict[str, Any],
        actor_source: str,
        conn: sqlite3.Connection | None = None,
        strict_actor_confirm: bool = True,
    ) -> tuple[str | None, str]:
        """Single validation gate shared by live writes AND replay (P0-01).

        Returns (error_reason_or_none, normalized_status).
        """
        tier = payload.get("tier")
        namespace = payload.get("namespace")
        entity_type = payload.get("entity_type")
        entity_id = payload.get("entity_id")
        schema_version = int(payload.get("schema_version", 1))
        valid_until = payload.get("valid_until")
        raw_status = payload.get("status") or "active"
        fact_body = payload.get("payload")

        if tier not in VALID_TIERS:
            return f"invalid_tier:{tier!r}", raw_status
        if actor_source not in VALID_ACTORS:
            return f"invalid_actor_source:{actor_source!r}", raw_status
        if not isinstance(fact_body, dict):
            return "fact_payload_not_object", raw_status

        if tier == "product_fact" and not (entity_id and str(entity_id).strip()):
            return "missing_entity_id_for_product_fact", raw_status
        if tier == "ephemeral" and not (valid_until and str(valid_until).strip()):
            return "missing_valid_until_for_ephemeral", raw_status

        # Contract validation
        if tier == "product_fact":
            schema = self.load_contract(str(namespace), str(entity_type), schema_version)
            if schema is None:
                return f"unregistered_contract:{namespace}/{entity_type}.v{schema_version}", raw_status
            try:
                validate_against_schema(fact_body, schema)
            except SchemaValidationError as exc:
                return f"schema_error:{exc}", raw_status
        elif tier != "explore_scratch":
            schema = self.load_contract(str(namespace), str(entity_type), schema_version)
            if schema is not None:
                try:
                    validate_against_schema(fact_body, schema)
                except SchemaValidationError as exc:
                    return f"schema_error:{exc}", raw_status

        # R19 / P0-01: Collector or untrusted proposal cannot promote compute-policy facts to active
        is_trusted_write = actor_source in ("trusted_user", "system_seed")
        has_trusted_confirm = is_trusted_write
        if not has_trusted_confirm and conn is not None and payload.get("confirmed_by_event_id"):
            has_trusted_confirm = self._check_trusted_actor(conn, payload.get("confirmed_by_event_id"))

        norm_status = raw_status
        if actor_source == "collector" and norm_status == "active":
            if strict_actor_confirm:
                return "collector_cannot_write_active_fact", "pending_confirmation"
            norm_status = "pending_confirmation"

        if tier in ("tactic", "wisdom") and namespace in COMPUTE_POLICY_NAMESPACES and not has_trusted_confirm:
            if strict_actor_confirm and norm_status == "active" and actor_source == "agent_proposal":
                # During live write callers downgrade; during replay of a forged active event we reject!
                return "unconfirmed_compute_policy_cannot_be_active", "pending_confirmation"
            norm_status = "pending_confirmation"

        if tier == "tactic" and not payload.get("preconditions") and norm_status == "active":
            norm_status = "pending_confirmation"

        return None, norm_status

    def _record_conflict(
        self,
        conn: sqlite3.Connection,
        event_id: str,
        reason: str,
        raw_event: dict[str, Any],
        existing_hash: str | None = None,
        incoming_hash: str | None = None,
    ) -> None:
        ts, _ = _now_parts()
        cid = f"cnf_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO event_conflicts (conflict_id, event_id, reason, existing_hash, incoming_hash, raw_json, detected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (cid, event_id, reason, existing_hash, incoming_hash, json.dumps(raw_event, ensure_ascii=False), ts),
        )

    def _reconcile_supersessions(self, conn: sqlite3.Connection) -> None:
        """Order-independent supersession: ONLY active facts supersede prior facts (P0-03 / C08 / C09)."""
        conn.execute("UPDATE facts SET status = base_status")
        rows = conn.execute(
            "SELECT fact_id, supersedes_id FROM facts WHERE base_status = 'active' AND supersedes_id IS NOT NULL AND supersedes_id != ''"
        ).fetchall()
        superseded_ids = {r["supersedes_id"] for r in rows if r["supersedes_id"] != r["fact_id"]}
        for sid in superseded_ids:
            conn.execute("UPDATE facts SET status = 'superseded' WHERE fact_id = ?", (sid,))

    def _apply_event_to_db(self, conn: sqlite3.Connection, event: dict[str, Any], *, is_replay: bool = False) -> str:
        if not isinstance(event, dict):
            self._record_conflict(conn, "unknown", "event_not_object", {"raw": str(event)})
            return "conflict_quarantined"
        for req in ("event_id", "event_type", "timestamp", "actor_source", "payload"):
            if req not in event:
                self._record_conflict(conn, str(event.get("event_id", "unknown")), f"missing_envelope_field:{req}", event)
                return "conflict_quarantined"

        eid = str(event["event_id"])
        etype = str(event["event_type"])
        ts = str(event["timestamp"])
        actor = str(event["actor_source"])
        payload = event["payload"]
        if not isinstance(payload, dict):
            self._record_conflict(conn, eid, "payload_not_object", event)
            return "conflict_quarantined"

        chash = compute_content_hash(etype, actor, payload)

        # P0-02 / C06 / C07: Content-hash idempotency & conflict quarantine
        existing = conn.execute("SELECT content_hash FROM events WHERE event_id = ?", (eid,)).fetchone()
        if existing is not None:
            ex_hash = existing["content_hash"] or ""
            if ex_hash == chash:
                return "skipped_duplicate"
            self._record_conflict(conn, eid, "duplicate_event_id_content_mismatch", event, ex_hash, chash)
            return "conflict_quarantined"

        # P0-01: Validate domain payloads BEFORE inserting into derived tables
        if etype == "fact_recorded":
            err, norm_status = self._validate_fact_payload(
                payload, actor, conn=conn, strict_actor_confirm=is_replay
            )
            if err is not None:
                self._record_conflict(conn, eid, f"invalid_fact_event:{err}", event, None, chash)
                return "conflict_quarantined"
        elif etype == "evidence_observed":
            env_schema = self.load_contract("evidence", "event_envelope", 1)
            if env_schema is not None:
                try:
                    validate_against_schema(payload, env_schema)
                except SchemaValidationError as exc:
                    self._record_conflict(conn, eid, f"invalid_evidence_event:{exc}", event, None, chash)
                    return "conflict_quarantined"
        elif etype == "exemplar_recorded":
            if payload.get("kind") not in VALID_EXEMPLAR_KINDS:
                self._record_conflict(conn, eid, f"invalid_exemplar_kind:{payload.get('kind')!r}", event, None, chash)
                return "conflict_quarantined"
            if payload.get("evidence_level") not in VALID_EXEMPLAR_LEVELS:
                self._record_conflict(conn, eid, f"invalid_exemplar_level:{payload.get('evidence_level')!r}", event, None, chash)
                return "conflict_quarantined"

        conn.execute(
            "INSERT INTO events (event_id, event_type, timestamp, actor_source, content_hash, payload_json) VALUES (?, ?, ?, ?, ?, ?)",
            (eid, etype, ts, actor, chash, json.dumps(payload, ensure_ascii=False)),
        )

        if etype == "fact_recorded":
            conn.execute(
                """
                INSERT OR REPLACE INTO facts (
                    fact_id, tier, namespace, entity_type, entity_id, schema_version,
                    scope_json, stage_tag, payload_json, base_status, status,
                    preconditions, falsification_condition, valid_until,
                    confirmed_by_event_id, source_event_id, supersedes_id,
                    release_id, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["fact_id"],
                    payload["tier"],
                    payload["namespace"],
                    payload["entity_type"],
                    payload.get("entity_id"),
                    int(payload.get("schema_version", 1)),
                    json.dumps(payload.get("scope", {}), ensure_ascii=False),
                    payload.get("stage_tag"),
                    json.dumps(payload["payload"], ensure_ascii=False),
                    norm_status,
                    norm_status,
                    payload.get("preconditions"),
                    payload.get("falsification_condition"),
                    payload.get("valid_until"),
                    payload.get("confirmed_by_event_id"),
                    eid,
                    payload.get("supersedes_id"),
                    payload.get("release_id"),
                    ts,
                ),
            )
            self._reconcile_supersessions(conn)
        elif etype == "snapshot_recorded":
            conn.execute(
                """
                INSERT OR REPLACE INTO derived_snapshots (
                    snapshot_id, product_id, site, namespace, payload_json,
                    run_id, release_id, policy_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["snapshot_id"],
                    payload["product_id"],
                    payload["site"],
                    payload["namespace"],
                    json.dumps(payload["payload"], ensure_ascii=False),
                    payload["run_id"],
                    payload["release_id"],
                    int(payload["policy_version"]),
                    ts,
                ),
            )
        elif etype == "entity_linked":
            conn.execute(
                """
                INSERT OR REPLACE INTO entity_links (
                    link_id, from_namespace, from_id, relation, to_namespace, to_id, source_event_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["link_id"],
                    payload["from_namespace"],
                    payload["from_id"],
                    payload["relation"],
                    payload["to_namespace"],
                    payload["to_id"],
                    eid,
                ),
            )
        elif etype == "evidence_observed":
            obs_id = payload.get("obs_id") or f"obs_{eid}"
            conn.execute(
                """
                INSERT OR REPLACE INTO observations (
                    obs_id, observation_type, workflow_id, evidence_level, task_id, run_id,
                    artifact_id, decision_id, build_id, device_id, scope_json, summary,
                    details_json, source_event_id, occurred_at, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    obs_id,
                    payload["observation_type"],
                    payload["workflow_id"],
                    payload["evidence_level"],
                    payload.get("task_id"),
                    payload.get("run_id"),
                    payload.get("artifact_id"),
                    payload.get("decision_id"),
                    payload.get("build_id"),
                    payload.get("device_id"),
                    json.dumps(payload.get("scope", {}), ensure_ascii=False),
                    payload["summary"],
                    json.dumps(payload.get("details", {}), ensure_ascii=False),
                    eid,
                    payload.get("occurred_at") or ts,
                    ts,
                ),
            )
        elif etype == "exemplar_recorded":
            conn.execute(
                """
                INSERT OR REPLACE INTO exemplars (
                    exemplar_id, kind, workflow_id, evidence_level, scope_json,
                    title, content_json, reason, rejection_scope, valid_until,
                    status, source_event_id, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["exemplar_id"],
                    payload["kind"],
                    payload["workflow_id"],
                    payload["evidence_level"],
                    json.dumps(payload.get("scope", {}), ensure_ascii=False),
                    payload["title"],
                    json.dumps(payload.get("content", {}), ensure_ascii=False),
                    payload.get("reason"),
                    payload.get("rejection_scope"),
                    payload.get("valid_until"),
                    payload.get("status", "active"),
                    eid,
                    ts,
                ),
            )
        elif etype == "decision_recorded":
            conn.execute(
                """
                INSERT OR REPLACE INTO decisions (
                    action_id, decision_batch_id, workflow_id, build_id, scope_json,
                    action_summary, status, execution_verified_at, confounders_json,
                    outcome_status, outcome_payload_json, source_event_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["action_id"],
                    payload["decision_batch_id"],
                    payload["workflow_id"],
                    payload.get("build_id"),
                    json.dumps(payload.get("scope", {}), ensure_ascii=False),
                    payload["action_summary"],
                    payload.get("status", "draft_generated"),
                    payload.get("execution_verified_at"),
                    json.dumps(payload.get("confounders", []), ensure_ascii=False),
                    payload.get("outcome_status", "pending"),
                    json.dumps(payload.get("outcome_payload", {}), ensure_ascii=False),
                    eid,
                    ts,
                    ts,
                ),
            )
        elif etype == "decision_updated":
            aid = payload["action_id"]
            row = conn.execute("SELECT * FROM decisions WHERE action_id = ?", (aid,)).fetchone()
            if row:
                new_status = payload.get("status") or row["status"]
                new_exec_at = payload.get("execution_verified_at") or row["execution_verified_at"]
                old_conf = json.loads(row["confounders_json"] or "[]")
                merged_conf = sorted(set(old_conf + list(payload.get("confounders") or [])))
                new_outcome_status = payload.get("outcome_status") or row["outcome_status"]
                # C26/C27: Unexecuted proposals cannot claim observed outcome; confounders prevent unqualified 'observed'
                if new_status != "execution_verified" and new_outcome_status == "observed":
                    new_outcome_status = "pending"
                if merged_conf and new_outcome_status == "observed":
                    new_outcome_status = "confounded"
                new_out_payload = payload.get("outcome_payload")
                out_json = json.dumps(new_out_payload, ensure_ascii=False) if new_out_payload is not None else row["outcome_payload_json"]
                conn.execute(
                    """
                    UPDATE decisions
                    SET status = ?, execution_verified_at = ?, confounders_json = ?,
                        outcome_status = ?, outcome_payload_json = ?, updated_at = ?
                    WHERE action_id = ?
                    """,
                    (new_status, new_exec_at, json.dumps(merged_conf, ensure_ascii=False), new_outcome_status, out_json, ts, aid),
                )
        elif etype == "release_purged":
            conn.execute("DELETE FROM derived_snapshots WHERE release_id = ?", (payload["release_id"],))
        return "applied"

    def quarantine_signal(self, reason: str, raw_record: dict[str, Any], workflow_id: str = "system") -> dict[str, Any]:
        """Retire pending_signals.jsonl: write quarantined signal as single append-only L0 evidence event."""
        return self.record_observation(
            observation_type="signal_quarantined",
            workflow_id=workflow_id,
            evidence_level="L0_observed",
            summary=f"Signal quarantined: {reason}",
            details={"reason": reason, "record": raw_record},
            actor_source="tool_run",
        )

    def record_observation(
        self,
        *,
        observation_type: str,
        workflow_id: str,
        summary: str,
        evidence_level: str = "L0_observed",
        task_id: str | None = None,
        run_id: str | None = None,
        artifact_id: str | None = None,
        decision_id: str | None = None,
        build_id: str | None = None,
        device_id: str | None = None,
        scope: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
        actor_source: str = "tool_run",
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        obs_id = f"obs_{uuid.uuid4().hex[:12]}"
        payload = {
            "obs_id": obs_id,
            "observation_type": observation_type,
            "workflow_id": workflow_id,
            "evidence_level": evidence_level,
            "task_id": task_id,
            "run_id": run_id,
            "artifact_id": artifact_id,
            "decision_id": decision_id,
            "build_id": build_id,
            "device_id": device_id,
            "scope": scope or {},
            "summary": summary,
            "details": details or {},
            "occurred_at": occurred_at,
        }
        env_schema = self.load_contract("evidence", "event_envelope", 1)
        if env_schema is not None:
            validate_against_schema(payload, env_schema)
        ev = self._write_event_file("evidence_observed", actor_source, payload)
        with self._connect() as conn:
            self._apply_event_to_db(conn, ev)
        return {"obs_id": obs_id, "event_id": ev["event_id"], "observation_type": observation_type}

    def record_exemplar(
        self,
        *,
        kind: str,
        workflow_id: str,
        evidence_level: str,
        title: str,
        content: dict[str, Any],
        scope: dict[str, Any] | None = None,
        reason: str | None = None,
        rejection_scope: str | None = None,
        valid_until: str | None = None,
        actor_source: str = "agent_proposal",
        user_quote: str | None = None,
    ) -> dict[str, Any]:
        if kind not in VALID_EXEMPLAR_KINDS:
            raise ValueError(f"Invalid exemplar kind: {kind!r}")
        if evidence_level not in VALID_EXEMPLAR_LEVELS:
            raise ValueError(f"Invalid exemplar evidence_level: {evidence_level!r}")
        # C16: Only trusted_user with explicit quote can mark an exemplar as 'confirmed'
        if evidence_level == "confirmed" and (actor_source != "trusted_user" or not (user_quote and user_quote.strip())):
            raise ValueError("Confirmed exemplars require actor_source='trusted_user' and verbatim user_quote")
        if kind == "rejected_candidate" and rejection_scope and rejection_scope not in VALID_REJECTION_SCOPES:
            raise ValueError(f"Invalid rejection_scope: {rejection_scope!r}")

        exemplar_id = f"exm_{uuid.uuid4().hex[:12]}"
        payload = {
            "exemplar_id": exemplar_id,
            "kind": kind,
            "workflow_id": workflow_id,
            "evidence_level": evidence_level,
            "scope": scope or {},
            "title": title,
            "content": content,
            "reason": reason,
            "rejection_scope": rejection_scope or ("this_time" if kind == "rejected_candidate" else None),
            "valid_until": valid_until,
            "user_quote": user_quote,
            "status": "active",
        }
        ev = self._write_event_file("exemplar_recorded", actor_source, payload)
        with self._connect() as conn:
            self._apply_event_to_db(conn, ev)
        return {"exemplar_id": exemplar_id, "event_id": ev["event_id"], "evidence_level": evidence_level}

    def record_decision(
        self,
        *,
        decision_batch_id: str,
        workflow_id: str,
        action_summary: str,
        scope: dict[str, Any] | None = None,
        build_id: str | None = None,
        action_id: str | None = None,
        status: str = "draft_generated",
    ) -> dict[str, Any]:
        if status not in VALID_DECISION_STATUSES:
            raise ValueError(f"Invalid decision status: {status!r}")
        aid = action_id or f"act_{uuid.uuid4().hex[:10]}"
        payload = {
            "action_id": aid,
            "decision_batch_id": decision_batch_id,
            "workflow_id": workflow_id,
            "build_id": build_id,
            "scope": scope or {},
            "action_summary": action_summary,
            "status": status,
            "execution_verified_at": None,
            "confounders": [],
            "outcome_status": "pending",
            "outcome_payload": {},
        }
        ev = self._write_event_file("decision_recorded", "tool_run", payload)
        with self._connect() as conn:
            self._apply_event_to_db(conn, ev)
        return {"action_id": aid, "decision_batch_id": decision_batch_id, "event_id": ev["event_id"]}

    def update_decision(
        self,
        *,
        action_id: str,
        status: str | None = None,
        execution_verified_at: str | None = None,
        confounders: list[str] | None = None,
        outcome_status: str | None = None,
        outcome_payload: dict[str, Any] | None = None,
        actor_source: str = "tool_run",
    ) -> dict[str, Any]:
        if status is not None and status not in VALID_DECISION_STATUSES:
            raise ValueError(f"Invalid decision status: {status!r}")
        if outcome_status is not None and outcome_status not in VALID_OUTCOME_STATUSES:
            raise ValueError(f"Invalid outcome_status: {outcome_status!r}")
        payload = {
            "action_id": action_id,
            "status": status,
            "execution_verified_at": execution_verified_at,
            "confounders": confounders or [],
            "outcome_status": outcome_status,
            "outcome_payload": outcome_payload,
        }
        ev = self._write_event_file("decision_updated", actor_source, payload)
        with self._connect() as conn:
            self._apply_event_to_db(conn, ev)
            row = conn.execute("SELECT status, outcome_status, confounders_json FROM decisions WHERE action_id = ?", (action_id,)).fetchone()
        return {
            "action_id": action_id,
            "event_id": ev["event_id"],
            "status": row["status"] if row else status,
            "outcome_status": row["outcome_status"] if row else outcome_status,
            "confounders": json.loads(row["confounders_json"]) if row else (confounders or []),
        }

    def record_fact(
        self,
        *,
        tier: str,
        namespace: str,
        entity_type: str,
        payload_raw: str | dict[str, Any],
        entity_id: str | None = None,
        schema_version: int = 1,
        scope: dict[str, Any] | None = None,
        stage_tag: str | None = None,
        preconditions: str | None = None,
        falsification_condition: str | None = None,
        valid_until: str | None = None,
        actor_source: str = "agent_proposal",
        confirmed_by_event_id: str | None = None,
        supersedes_id: str | None = None,
        release_id: str = "v1.1.0",
        status: str | None = None,
        user_quote: str | None = None,
        recorded_at: str | None = None,
    ) -> dict[str, Any]:
        if actor_source == "trusted_user" and not (user_quote and user_quote.strip()):
            raise ValueError("trusted_user writes require the family member's verbatim quote (user_quote) as audit evidence")
        if tier not in VALID_TIERS:
            raise ValueError(f"Invalid tier {tier!r}; must be one of {sorted(VALID_TIERS)}")
        if actor_source not in VALID_ACTORS:
            raise ValueError(f"Invalid actor_source {actor_source!r}")

        payload = loads_strict_json(payload_raw) if isinstance(payload_raw, str) else loads_strict_json(json.dumps(payload_raw))

        # Quarantine B14/B15 into append-only evidence events before raising
        if tier == "product_fact" and not (entity_id and str(entity_id).strip()):
            self.quarantine_signal(
                "missing_entity_id_for_product_fact",
                {"tier": tier, "namespace": namespace, "entity_type": entity_type, "payload": payload},
                workflow_id=namespace,
            )
            raise ValueError("product_fact requires entity_id; quarantined as append-only event")
        if tier == "ephemeral" and not valid_until:
            self.quarantine_signal(
                "missing_valid_until_for_ephemeral",
                {"tier": tier, "namespace": namespace, "entity_type": entity_type, "payload": payload},
                workflow_id=namespace,
            )
            raise ValueError("ephemeral fact requires valid_until ('single_run' or YYYY-MM-DD)")

        # Check formal schema contract
        if tier == "product_fact":
            schema = self.load_contract(namespace, entity_type, schema_version)
            if schema is None:
                raise SchemaValidationError(
                    f"No registered contract for {namespace}/{entity_type}.v{schema_version}; use tier='explore_scratch' during exploration"
                )
            validate_against_schema(payload, schema)
        elif tier != "explore_scratch":
            schema = self.load_contract(namespace, entity_type, schema_version)
            if schema is not None:
                validate_against_schema(payload, schema)

        with self._connect() as conn:
            is_trusted_write = actor_source in ("trusted_user", "system_seed")
            has_trusted_confirm = is_trusted_write or self._check_trusted_actor(conn, confirmed_by_event_id)
            effective_status = status or "active"

            if actor_source == "collector":
                effective_status = "pending_confirmation"
            elif tier in ("tactic", "wisdom") and namespace in COMPUTE_POLICY_NAMESPACES and not has_trusted_confirm:
                effective_status = "pending_confirmation"
            if tier == "tactic" and not preconditions:
                effective_status = "pending_confirmation" if effective_status == "active" else effective_status

            fact_id = f"fact_{uuid.uuid4().hex[:12]}"
            ts_, stamp_ = _now_parts()
            pre_eid = f"evt_{stamp_}_{uuid.uuid4().hex[:8]}"
            event_payload = {
                "fact_id": fact_id,
                "tier": tier,
                "namespace": namespace,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "schema_version": schema_version,
                "scope": scope or {},
                "stage_tag": stage_tag,
                "payload": payload,
                "status": effective_status,
                "preconditions": preconditions,
                "falsification_condition": falsification_condition,
                "valid_until": valid_until,
                "confirmed_by_event_id": confirmed_by_event_id or (pre_eid if is_trusted_write else None),
                "supersedes_id": supersedes_id,
                "release_id": release_id,
            }
            if user_quote:
                event_payload["user_quote"] = user_quote
            event = self._write_event_file(
                "fact_recorded", actor_source, event_payload, event_id=pre_eid, timestamp=recorded_at or ts_
            )
            self._apply_event_to_db(conn, event, is_replay=False)

        self.render_views()
        return {"fact_id": fact_id, "event_id": event["event_id"], "status": effective_status, "tier": tier}

    def record_snapshot(
        self,
        *,
        product_id: str,
        site: str,
        namespace: str,
        payload_raw: str | dict[str, Any],
        run_id: str,
        release_id: str,
        policy_version: int = 1,
        schema_version: int = 1,
    ) -> dict[str, Any]:
        payload = loads_strict_json(payload_raw) if isinstance(payload_raw, str) else loads_strict_json(json.dumps(payload_raw))
        schema = self.load_contract("product", "snapshot", schema_version)
        if schema is not None and namespace == "product":
            validate_against_schema(payload, schema)
        snapshot_id = f"snap_{uuid.uuid4().hex[:12]}"
        event = self._write_event_file(
            "snapshot_recorded",
            "tool_run",
            {
                "snapshot_id": snapshot_id,
                "product_id": product_id,
                "site": site,
                "namespace": namespace,
                "payload": payload,
                "run_id": run_id,
                "release_id": release_id,
                "policy_version": policy_version,
            },
        )
        with self._connect() as conn:
            self._apply_event_to_db(conn, event)
        return {"snapshot_id": snapshot_id, "event_id": event["event_id"]}

    def link_entities(
        self,
        *,
        from_namespace: str,
        from_id: str,
        relation: str,
        to_namespace: str,
        to_id: str,
        actor_source: str = "tool_run",
    ) -> dict[str, Any]:
        link_id = f"lnk_{uuid.uuid4().hex[:12]}"
        event = self._write_event_file(
            "entity_linked",
            actor_source,
            {
                "link_id": link_id,
                "from_namespace": from_namespace,
                "from_id": from_id,
                "relation": relation,
                "to_namespace": to_namespace,
                "to_id": to_id,
            },
        )
        with self._connect() as conn:
            self._apply_event_to_db(conn, event)
        return {"link_id": link_id, "event_id": event["event_id"]}

    def purge_derived_by_release(self, release_id: str) -> dict[str, Any]:
        event = self._write_event_file("release_purged", "tool_run", {"release_id": release_id})
        with self._connect() as conn:
            cur = conn.execute("SELECT COUNT(*) AS cnt FROM derived_snapshots WHERE release_id = ?", (release_id,))
            before_cnt = int(cur.fetchone()["cnt"])
            self._apply_event_to_db(conn, event)
        return {"purged_release_id": release_id, "purged_snapshot_count": before_cnt}

    def query_active(
        self,
        *,
        namespace: str | None = None,
        entity_id: str | None = None,
        site: str | None = None,
        stage: str | None = None,
        as_of_date: str | None = None,
        include_single_run: bool = False,
        include_pending: bool = False,
        include_all_entities: bool = False,
        include_all_scopes: bool = False,
    ) -> dict[str, Any]:
        ref_date = as_of_date or _today_str()
        statuses = ("active", "pending_confirmation") if include_pending else ("active",)
        placeholders = ",".join("?" for _ in statuses)

        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM facts WHERE status IN ({placeholders}) ORDER BY recorded_at ASC", statuses).fetchall()
            snaps = conn.execute("SELECT * FROM derived_snapshots ORDER BY created_at DESC").fetchall()

        wisdom, tactics, ephemeral, product_facts = [], [], [], []
        for r in rows:
            tier = r["tier"]
            if tier == "explore_scratch":
                continue

            # C12: Never return facts recorded AFTER as_of_date during historical replay
            rec_date = (r["recorded_at"] or "")[:10]
            if as_of_date and rec_date and rec_date > ref_date:
                continue

            scope = json.loads(r["scope_json"])
            valid_until = r["valid_until"]
            if tier == "ephemeral":
                if valid_until == "single_run" and not include_single_run:
                    continue
                if valid_until and valid_until != "single_run" and valid_until < ref_date:
                    continue

            # Namespace isolation (P0-04)
            if namespace:
                ns_match = r["namespace"] == namespace
                cross_ok = tier == "wisdom" and (r["namespace"] in (namespace, "global") or scope.get("cross_namespace") is True)
                prod_ok = tier == "product_fact" and entity_id and r["entity_id"] == entity_id
                if not (ns_match or cross_ok or prod_ok):
                    continue

            # Entity isolation (P0-04 / C10): missing entity_id MUST NOT leak entity-specific records
            r_eid = (r["entity_id"] or "").strip()
            if entity_id is None:
                if not include_all_entities and (tier == "product_fact" or r_eid != ""):
                    continue
            else:
                if tier == "product_fact" and r_eid != entity_id:
                    continue
                if tier in ("tactic", "ephemeral", "wisdom") and r_eid and r_eid != entity_id:
                    continue

            # Site isolation (P0-04 / C11): UK MUST NOT match EU.
            # Exception: when caller queries by exact unique entity_id and omits site, return that entity's own product_fact identity.
            exact_entity_lookup = (tier == "product_fact" and entity_id is not None and r_eid == entity_id and site is None)
            if not exact_entity_lookup and not _site_matches(scope.get("site"), site, include_all_scopes):
                continue

            # Stage tag filter
            r_stage = (r["stage_tag"] or scope.get("stage") or "").strip().lower()
            if stage and r_stage and r_stage not in (stage.strip().lower(), "all"):
                continue

            entry = {
                "fact_id": r["fact_id"],
                "tier": tier,
                "namespace": r["namespace"],
                "entity_type": r["entity_type"],
                "entity_id": r["entity_id"],
                "schema_version": r["schema_version"],
                "scope": scope,
                "stage_tag": r["stage_tag"],
                "payload": json.loads(r["payload_json"]),
                "status": r["status"],
                "preconditions": r["preconditions"],
                "falsification_condition": r["falsification_condition"],
                "valid_until": valid_until,
                "source_event_id": r["source_event_id"],
                "recorded_at": r["recorded_at"],
            }
            if tier == "wisdom":
                wisdom.append(entry)
            elif tier == "tactic":
                tactics.append(entry)
            elif tier == "ephemeral":
                ephemeral.append(entry)
            elif tier == "product_fact":
                product_facts.append(entry)

        # Latest snapshot only per (product_id, site, namespace), filtered by namespace/site/as_of_date
        seen_snap_keys: set[tuple[str, str, str]] = set()
        matched_snaps = []
        for s in snaps:
            s_date = (s["created_at"] or "")[:10]
            if as_of_date and s_date and s_date > ref_date:
                continue
            if entity_id and s["product_id"] != entity_id:
                continue
            if site and s["site"].upper() != site.upper():
                continue
            if namespace and s["namespace"] not in (namespace, "product"):
                continue
            skey = (s["product_id"], s["site"].upper(), s["namespace"])
            if skey in seen_snap_keys:
                continue
            seen_snap_keys.add(skey)
            matched_snaps.append({
                "snapshot_id": s["snapshot_id"],
                "product_id": s["product_id"],
                "site": s["site"],
                "namespace": s["namespace"],
                "payload": json.loads(s["payload_json"]),
                "run_id": s["run_id"],
                "release_id": s["release_id"],
                "policy_version": s["policy_version"],
                "created_at": s["created_at"],
            })

        return {
            "as_of_date": ref_date,
            "wisdom": wisdom,
            "tactics": tactics,
            "ephemeral": ephemeral,
            "product_facts": product_facts,
            "derived_snapshots": matched_snaps,
        }

    def query_exemplars(
        self,
        *,
        workflow_id: str | None = None,
        confirmed_only: bool = True,
        site: str | None = None,
        as_of_date: str | None = None,
    ) -> list[dict[str, Any]]:
        ref_date = as_of_date or _today_str()
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM exemplars WHERE status = 'active' ORDER BY recorded_at DESC").fetchall()
        out = []
        for r in rows:
            if workflow_id and r["workflow_id"] != workflow_id:
                continue
            if confirmed_only and r["evidence_level"] != "confirmed":
                continue
            if r["valid_until"] and r["valid_until"] < ref_date:
                continue
            scope = json.loads(r["scope_json"])
            if site and not _site_matches(scope.get("site"), site, include_all_scopes=False):
                continue
            out.append({
                "exemplar_id": r["exemplar_id"],
                "kind": r["kind"],
                "workflow_id": r["workflow_id"],
                "evidence_level": r["evidence_level"],
                "scope": scope,
                "title": r["title"],
                "content": json.loads(r["content_json"]),
                "reason": r["reason"],
                "rejection_scope": r["rejection_scope"],
                "valid_until": r["valid_until"],
                "recorded_at": r["recorded_at"],
            })
        return out

    def query_decisions(self, *, workflow_id: str | None = None, entity_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM decisions ORDER BY updated_at DESC").fetchall()
        out = []
        for r in rows:
            if workflow_id and r["workflow_id"] != workflow_id:
                continue
            scope = json.loads(r["scope_json"])
            if entity_id and scope.get("entity_id") not in (None, entity_id):
                continue
            out.append({
                "action_id": r["action_id"],
                "decision_batch_id": r["decision_batch_id"],
                "workflow_id": r["workflow_id"],
                "build_id": r["build_id"],
                "scope": scope,
                "action_summary": r["action_summary"],
                "status": r["status"],
                "execution_verified_at": r["execution_verified_at"],
                "confounders": json.loads(r["confounders_json"]),
                "outcome_status": r["outcome_status"],
                "outcome_payload": json.loads(r["outcome_payload_json"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            })
        return out

    def query_observations(self, *, workflow_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if workflow_id:
                rows = conn.execute(
                    "SELECT * FROM observations WHERE workflow_id = ? ORDER BY recorded_at DESC LIMIT ?",
                    (workflow_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM observations ORDER BY recorded_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            {
                "obs_id": r["obs_id"],
                "observation_type": r["observation_type"],
                "workflow_id": r["workflow_id"],
                "evidence_level": r["evidence_level"],
                "task_id": r["task_id"],
                "run_id": r["run_id"],
                "artifact_id": r["artifact_id"],
                "decision_id": r["decision_id"],
                "build_id": r["build_id"],
                "scope": json.loads(r["scope_json"]),
                "summary": r["summary"],
                "details": json.loads(r["details_json"]),
                "occurred_at": r["occurred_at"],
                "recorded_at": r["recorded_at"],
            }
            for r in rows
        ]

    def get_conflicts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM event_conflicts ORDER BY detected_at DESC").fetchall()
        return [dict(r) for r in rows]

    def rebuild(self, *, allow_partial: bool = False) -> dict[str, Any]:
        """Rebuild SQLite atomically via temp DB. Preserves prior usable DB if any event file is corrupt (C25)."""
        tmp_db = self.runtime_dir / f"memory.db.rebuild.{uuid.uuid4().hex[:6]}"
        event_files = sorted(self.events_dir.glob("*.json"))
        corrupt_files: list[dict[str, str]] = []
        loaded = 0
        applied = 0
        skipped = 0
        conflicts = 0

        try:
            with self._connect(tmp_db) as conn:
                _create_schema(conn)
                for ef in event_files:
                    try:
                        data = loads_strict_json(ef.read_text(encoding="utf-8"))
                    except Exception as exc:
                        corrupt_files.append({"file": ef.name, "error": str(exc)})
                        continue
                    events = data if isinstance(data, list) else [data]
                    for ev in events:
                        res = self._apply_event_to_db(conn, ev, is_replay=True)
                        loaded += 1
                        if res == "applied":
                            applied += 1
                        elif res == "skipped_duplicate":
                            skipped += 1
                        elif res == "conflict_quarantined":
                            conflicts += 1
                self._reconcile_supersessions(conn)
                conn.commit()
        except Exception as exc:
            if tmp_db.exists():
                tmp_db.unlink(missing_ok=True)
            return {
                "ok": False,
                "preserved_previous_db": self.db_path.exists(),
                "error": str(exc),
                "corrupt_files": corrupt_files,
            }

        if corrupt_files and not allow_partial:
            tmp_db.unlink(missing_ok=True)
            return {
                "ok": False,
                "preserved_previous_db": self.db_path.exists(),
                "events_replayed": loaded,
                "corrupt_files": corrupt_files,
                "conflicts": conflicts,
            }

        os.replace(tmp_db, self.db_path)
        self.render_views()
        return {
            "ok": len(corrupt_files) == 0,
            "preserved_previous_db": False,
            "events_replayed": loaded,
            "applied": applied,
            "skipped_duplicates": skipped,
            "conflicts": conflicts,
            "corrupt_files": corrupt_files,
            "db_path": str(self.db_path),
        }

    def render_views(self) -> None:
        data = self.query_active(
            include_pending=True,
            include_all_entities=True,
            include_all_scopes=True,
        )
        lines = [
            "# 智慧与策略视图（自动由 memory.db 渲染，请勿手改）",
            "",
            "## 长期高价值商业逻辑（Wisdom）",
            "",
        ]
        if not data["wisdom"]:
            lines.append("_暂无_")
        for item in data["wisdom"]:
            lines.append(f"- **[{item['fact_id']}] ({item['status']})** `{item['namespace']}`: {json.dumps(item['payload'], ensure_ascii=False)}")
            if item["falsification_condition"]:
                lines.append(f"  - 失效/可证伪条件：{item['falsification_condition']}")

        lines.extend(["", "## 带边界条件策略（Tactics）", ""])
        if not data["tactics"]:
            lines.append("_暂无_")
        for item in data["tactics"]:
            stage_s = f" 阶段=`{item['stage_tag']}`" if item.get("stage_tag") else ""
            lines.append(f"- **[{item['fact_id']}] ({item['status']})** `{item['namespace']}` 范围=`{item['scope']}`{stage_s}: {json.dumps(item['payload'], ensure_ascii=False)}")
            if item["preconditions"]:
                lines.append(f"  - 适用前提：{item['preconditions']}")
            if item["falsification_condition"]:
                lines.append(f"  - 失效/可证伪条件：{item['falsification_condition']}")

        lines.extend(["", "## 临时与偶发情况（Ephemeral）", ""])
        if not data["ephemeral"]:
            lines.append("_暂无有效临时记录_")
        for item in data["ephemeral"]:
            lines.append(f"- **[{item['fact_id']}]** 实体=`{item['entity_id'] or '全局'}` 失效于 `{item['valid_until']}`: {json.dumps(item['payload'], ensure_ascii=False)}")

        (self.views_dir / "WISDOM_AND_TACTICS.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

        p_lines = ["# 商品活档案视图（自动由 memory.db 渲染，请勿手改）", ""]
        if not data["product_facts"]:
            p_lines.append("_暂无_")
        for item in data["product_facts"]:
            p = item["payload"]
            title = p.get("title", item["entity_id"])
            asin = p.get("asin") or "待上架"
            p_lines.append(f"## {item['entity_id']} — {title} (`{asin}`)")
            p_lines.append(f"- 站点：{p.get('primary_site')} | 阶段：{p.get('lifecycle_stage')} | 季节品：{p.get('is_seasonal', False)}")
            if p.get("confirmed_specs"):
                p_lines.append(f"- 已确认客观规格：{json.dumps(p['confirmed_specs'], ensure_ascii=False)}")
            if p.get("locked_cells"):
                p_lines.append(f"- 人工锁定格：{p['locked_cells']}")
            if p.get("incompatible_keywords"):
                p_lines.append(f"- 已验证不兼容词：{p['incompatible_keywords']}")
            p_lines.append("")
        (self.views_dir / "PRODUCTS.md").write_text("\n".join(p_lines).rstrip() + "\n", encoding="utf-8")

        ex_all = self.query_exemplars(confirmed_only=False)
        e_lines = ["# 标杆样板与避坑视图（自动由 memory.db 渲染，请勿手改）", ""]
        if not ex_all:
            e_lines.append("_暂无_")
        for ex in ex_all:
            e_lines.append(f"- **[{ex['kind']} / {ex['evidence_level']}]** `{ex['workflow_id']}` {ex['title']}")
            if ex.get("reason"):
                e_lines.append(f"  - 原因：{ex['reason']}（范围：{ex.get('rejection_scope') or 'n/a'}）")
        (self.views_dir / "EXEMPLARS.md").write_text("\n".join(e_lines).rstrip() + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Protected contract-validated memory store (v1.1).")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rb = sub.add_parser("rebuild", help="Atomically rebuild SQLite DB and views from memory/events/*.json")
    p_rb.add_argument("--allow-partial", action="store_true")

    p_rf = sub.add_parser("record-fact")
    p_rf.add_argument("--tier", required=True, choices=sorted(VALID_TIERS))
    p_rf.add_argument("--namespace", required=True)
    p_rf.add_argument("--entity-type", required=True)
    p_rf.add_argument("--entity-id", default=None)
    p_rf.add_argument("--schema-version", type=int, default=1)
    p_rf.add_argument("--scope", default="{}")
    p_rf.add_argument("--stage-tag", default=None)
    p_rf.add_argument("--payload", required=True)
    p_rf.add_argument("--preconditions", default=None)
    p_rf.add_argument("--falsification", default=None)
    p_rf.add_argument("--valid-until", default=None)
    p_rf.add_argument("--actor", default="agent_proposal", choices=["agent_proposal", "tool_run", "trusted_user"])
    p_rf.add_argument("--user-quote", default=None)
    p_rf.add_argument("--confirmed-by", default=None)
    p_rf.add_argument("--supersedes", default=None)
    p_rf.add_argument("--release-id", default="v1.1.0")

    p_sig = sub.add_parser("record-signal")
    p_sig.add_argument("--reason", required=True)
    p_sig.add_argument("--record", required=True)
    p_sig.add_argument("--workflow-id", default="system")

    p_obs = sub.add_parser("record-observation")
    p_obs.add_argument("--type", required=True)
    p_obs.add_argument("--workflow-id", required=True)
    p_obs.add_argument("--summary", required=True)
    p_obs.add_argument("--evidence-level", default="L0_observed", choices=["L0_observed", "L1_interpretation"])
    p_obs.add_argument("--task-id", default=None)
    p_obs.add_argument("--details", default="{}")

    p_sn = sub.add_parser("record-snapshot")
    p_sn.add_argument("--product-id", required=True)
    p_sn.add_argument("--site", required=True)
    p_sn.add_argument("--namespace", default="product")
    p_sn.add_argument("--payload", required=True)
    p_sn.add_argument("--run-id", required=True)
    p_sn.add_argument("--release-id", required=True)
    p_sn.add_argument("--policy-version", type=int, default=1)

    p_ln = sub.add_parser("link-entities")
    p_ln.add_argument("--from-ns", required=True)
    p_ln.add_argument("--from-id", required=True)
    p_ln.add_argument("--relation", required=True)
    p_ln.add_argument("--to-ns", required=True)
    p_ln.add_argument("--to-id", required=True)

    p_q = sub.add_parser("query")
    p_q.add_argument("--namespace", default=None)
    p_q.add_argument("--entity-id", default=None)
    p_q.add_argument("--site", default=None)
    p_q.add_argument("--stage", default=None)
    p_q.add_argument("--as-of", default=None)
    p_q.add_argument("--include-single-run", action="store_true")
    p_q.add_argument("--include-pending", action="store_true")
    p_q.add_argument("--include-all-entities", action="store_true")
    p_q.add_argument("--include-all-scopes", action="store_true")

    p_pr = sub.add_parser("purge-release")
    p_pr.add_argument("--release-id", required=True)

    args = parser.parse_args()
    store = MemoryStore(Path(args.root))

    try:
        if args.cmd == "rebuild":
            out = store.rebuild(allow_partial=args.allow_partial)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            sys.exit(0 if out["ok"] else 1)
        elif args.cmd == "record-fact":
            out = store.record_fact(
                tier=args.tier,
                namespace=args.namespace,
                entity_type=args.entity_type,
                payload_raw=args.payload,
                entity_id=args.entity_id,
                schema_version=args.schema_version,
                scope=loads_strict_json(args.scope),
                stage_tag=args.stage_tag,
                preconditions=args.preconditions,
                falsification_condition=args.falsification,
                valid_until=args.valid_until,
                actor_source=args.actor,
                user_quote=args.user_quote,
                confirmed_by_event_id=args.confirmed_by,
                supersedes_id=args.supersedes,
                release_id=args.release_id,
            )
        elif args.cmd == "record-signal":
            out = store.quarantine_signal(args.reason, loads_strict_json(args.record), workflow_id=args.workflow_id)
        elif args.cmd == "record-observation":
            out = store.record_observation(
                observation_type=args.type,
                workflow_id=args.workflow_id,
                summary=args.summary,
                evidence_level=args.evidence_level,
                task_id=args.task_id,
                details=loads_strict_json(args.details),
            )
        elif args.cmd == "record-snapshot":
            out = store.record_snapshot(
                product_id=args.product_id,
                site=args.site,
                namespace=args.namespace,
                payload_raw=args.payload,
                run_id=args.run_id,
                release_id=args.release_id,
                policy_version=args.policy_version,
            )
        elif args.cmd == "link-entities":
            out = store.link_entities(
                from_namespace=args.from_ns,
                from_id=args.from_id,
                relation=args.relation,
                to_namespace=args.to_ns,
                to_id=args.to_id,
            )
        elif args.cmd == "query":
            out = store.query_active(
                namespace=args.namespace,
                entity_id=args.entity_id,
                site=args.site,
                stage=args.stage,
                as_of_date=args.as_of,
                include_single_run=args.include_single_run,
                include_pending=args.include_pending,
                include_all_entities=args.include_all_entities,
                include_all_scopes=args.include_all_scopes,
            )
        elif args.cmd == "purge-release":
            out = store.purge_derived_by_release(args.release_id)
        else:
            sys.exit(2)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    except (DuplicateJsonKeyError, SchemaValidationError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
