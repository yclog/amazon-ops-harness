#!/usr/bin/env python3
"""Unified contract-validated memory store backed by immutable event JSON files + rebuildable SQLite."""

import argparse
import json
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
VALID_ACTORS = {"trusted_user", "system_seed", "agent_proposal", "tool_run"}


def _now_parts() -> tuple[str, str]:
    now = datetime.now(timezone.utc).astimezone()
    return now.isoformat(timespec="seconds"), now.strftime("%Y%m%dT%H%M%S")


def _today_str() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


class MemoryStore:
    def __init__(self, root: Path | None = None):
        self.root = (root or DEFAULT_ROOT).resolve()
        self.events_dir = self.root / "memory" / "events"
        self.runtime_dir = self.root / "memory" / "runtime"
        self.views_dir = self.root / "memory" / "views"
        self.contracts_dir = self.root / "contracts"
        self.pending_path = self.root / "memory" / "pending_signals.jsonl"
        self.db_path = self.runtime_dir / "memory.db"
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.views_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    actor_source TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS facts (
                    fact_id TEXT PRIMARY KEY,
                    tier TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT,
                    schema_version INTEGER NOT NULL,
                    scope_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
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
                """
            )

    def _write_event_file(self, event_type: str, actor_source: str, payload: dict[str, Any], event_id: str | None = None) -> dict[str, Any]:
        ts, stamp = _now_parts()
        eid = event_id or f"evt_{stamp}_{uuid.uuid4().hex[:8]}"
        event = {
            "event_id": eid,
            "event_type": event_type,
            "timestamp": ts,
            "actor_source": actor_source,
            "payload": payload,
        }
        fname = f"{stamp}_{eid.split('_')[-1]}_{event_type}.json"
        out_path = self.events_dir / fname
        out_path.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
        return event

    def load_contract(self, namespace: str, entity_type: str, schema_version: int) -> dict[str, Any] | None:
        path = self.contracts_dir / namespace / f"{entity_type}.v{schema_version}.schema.json"
        if not path.exists():
            return None
        return loads_strict_json(path.read_text(encoding="utf-8"))

    def quarantine_signal(self, reason: str, raw_record: dict[str, Any]) -> None:
        ts, _ = _now_parts()
        self.pending_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"timestamp": ts, "reason": reason, "record": raw_record}
        with self.pending_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _apply_event_to_db(self, conn: sqlite3.Connection, event: dict[str, Any]) -> None:
        eid = event["event_id"]
        etype = event["event_type"]
        ts = event["timestamp"]
        actor = event["actor_source"]
        payload = event["payload"]

        conn.execute(
            "INSERT OR IGNORE INTO events (event_id, event_type, timestamp, actor_source, payload_json) VALUES (?, ?, ?, ?, ?)",
            (eid, etype, ts, actor, json.dumps(payload, ensure_ascii=False)),
        )

        if etype == "fact_recorded":
            sup = payload.get("supersedes_id")
            if sup:
                conn.execute("UPDATE facts SET status = 'superseded' WHERE fact_id = ?", (sup,))
            conn.execute(
                """
                INSERT OR REPLACE INTO facts (
                    fact_id, tier, namespace, entity_type, entity_id, schema_version,
                    scope_json, payload_json, status, preconditions, falsification_condition,
                    valid_until, confirmed_by_event_id, source_event_id, supersedes_id,
                    release_id, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["fact_id"],
                    payload["tier"],
                    payload["namespace"],
                    payload["entity_type"],
                    payload.get("entity_id"),
                    int(payload.get("schema_version", 1)),
                    json.dumps(payload.get("scope", {}), ensure_ascii=False),
                    json.dumps(payload["payload"], ensure_ascii=False),
                    payload["status"],
                    payload.get("preconditions"),
                    payload.get("falsification_condition"),
                    payload.get("valid_until"),
                    payload.get("confirmed_by_event_id"),
                    eid,
                    sup,
                    payload.get("release_id"),
                    ts,
                ),
            )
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
        elif etype == "release_purged":
            conn.execute("DELETE FROM derived_snapshots WHERE release_id = ?", (payload["release_id"],))

    def _check_trusted_actor(self, conn: sqlite3.Connection, event_id: str | None) -> bool:
        if not event_id:
            return False
        row = conn.execute("SELECT actor_source FROM events WHERE event_id = ?", (event_id,)).fetchone()
        return bool(row and row["actor_source"] in ("trusted_user", "system_seed"))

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
        preconditions: str | None = None,
        falsification_condition: str | None = None,
        valid_until: str | None = None,
        actor_source: str = "agent_proposal",
        confirmed_by_event_id: str | None = None,
        supersedes_id: str | None = None,
        release_id: str = "v1.0.0",
        status: str | None = None,
        user_quote: str | None = None,
    ) -> dict[str, Any]:
        if actor_source == "trusted_user" and not (user_quote and user_quote.strip()):
            raise ValueError("trusted_user writes require the family member's verbatim quote (user_quote) as audit evidence")
        if tier not in VALID_TIERS:
            raise ValueError(f"Invalid tier {tier!r}; must be one of {sorted(VALID_TIERS)}")
        if actor_source not in VALID_ACTORS:
            raise ValueError(f"Invalid actor_source {actor_source!r}")

        payload = loads_strict_json(payload_raw) if isinstance(payload_raw, str) else loads_strict_json(json.dumps(payload_raw))

        # Guard S03 / B14: Never widen a product_fact lacking entity_id into global memory
        if tier == "product_fact" and not (entity_id and str(entity_id).strip()):
            self.quarantine_signal(
                "missing_entity_id_for_product_fact",
                {"tier": tier, "namespace": namespace, "entity_type": entity_type, "payload": payload},
            )
            raise ValueError("product_fact requires entity_id; quarantined into pending_signals.jsonl")

        # Guard B15: Ephemeral facts require explicit valid_until ('single_run' or ISO date YYYY-MM-DD)
        if tier == "ephemeral" and not valid_until:
            self.quarantine_signal(
                "missing_valid_until_for_ephemeral",
                {"tier": tier, "namespace": namespace, "entity_type": entity_type, "payload": payload},
            )
            raise ValueError("ephemeral fact requires valid_until ('single_run' or YYYY-MM-DD)")

        # Guard S06: Formal facts must match a registered versioned schema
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

        # Guard R19: Compute-policy tactics/wisdom cannot become active without trusted_user/system_seed confirmation
        with self._connect() as conn:
            is_trusted_write = actor_source in ("trusted_user", "system_seed")
            has_trusted_confirm = is_trusted_write or self._check_trusted_actor(conn, confirmed_by_event_id)
            effective_status = status or "active"

            if tier in ("tactic", "wisdom") and namespace in COMPUTE_POLICY_NAMESPACES and not has_trusted_confirm:
                effective_status = "pending_confirmation"
            if tier == "tactic" and not preconditions:
                effective_status = "pending_confirmation" if effective_status == "active" else effective_status

            fact_id = f"fact_{uuid.uuid4().hex[:12]}"
            event_payload = {
                "fact_id": fact_id,
                "tier": tier,
                "namespace": namespace,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "schema_version": schema_version,
                "scope": scope or {},
                "payload": payload,
                "status": effective_status,
                "preconditions": preconditions,
                "falsification_condition": falsification_condition,
                "valid_until": valid_until,
                "confirmed_by_event_id": confirmed_by_event_id,
                "supersedes_id": supersedes_id,
                "release_id": release_id,
            }
            ts_, stamp_ = _now_parts()
            pre_eid = f"evt_{stamp_}_{uuid.uuid4().hex[:8]}"
            if is_trusted_write and not event_payload["confirmed_by_event_id"]:
                event_payload["confirmed_by_event_id"] = pre_eid
            if user_quote:
                event_payload["user_quote"] = user_quote
            event = self._write_event_file("fact_recorded", actor_source, event_payload, event_id=pre_eid)
            self._apply_event_to_db(conn, event)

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
        as_of_date: str | None = None,
        include_single_run: bool = False,
        include_pending: bool = False,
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
            scope = json.loads(r["scope_json"])
            valid_until = r["valid_until"]
            if tier == "ephemeral":
                if valid_until == "single_run" and not include_single_run:
                    continue
                if valid_until and valid_until != "single_run" and valid_until < ref_date:
                    continue
            if namespace and r["namespace"] != namespace and tier not in ("wisdom",):
                if not (tier == "product_fact" and entity_id and r["entity_id"] == entity_id):
                    continue
            if entity_id and tier in ("product_fact", "ephemeral") and r["entity_id"] and r["entity_id"] != entity_id:
                continue
            if site and scope.get("site") and scope.get("site") not in (site, "ALL", "EU"):
                continue

            entry = {
                "fact_id": r["fact_id"],
                "tier": tier,
                "namespace": r["namespace"],
                "entity_type": r["entity_type"],
                "entity_id": r["entity_id"],
                "schema_version": r["schema_version"],
                "scope": scope,
                "payload": json.loads(r["payload_json"]),
                "status": r["status"],
                "preconditions": r["preconditions"],
                "falsification_condition": r["falsification_condition"],
                "valid_until": valid_until,
                "source_event_id": r["source_event_id"],
            }
            if tier == "wisdom":
                wisdom.append(entry)
            elif tier == "tactic":
                tactics.append(entry)
            elif tier == "ephemeral":
                ephemeral.append(entry)
            elif tier == "product_fact":
                product_facts.append(entry)

        matched_snaps = []
        for s in snaps:
            if entity_id and s["product_id"] != entity_id:
                continue
            if site and s["site"] != site:
                continue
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

    def rebuild(self) -> dict[str, Any]:
        """Rebuild SQLite database deterministically from immutable memory/events/*.json files."""
        if self.db_path.exists():
            self.db_path.unlink()
        self._init_db()

        event_files = sorted(self.events_dir.glob("*.json"))
        loaded = 0
        with self._connect() as conn:
            for ef in event_files:
                data = loads_strict_json(ef.read_text(encoding="utf-8"))
                # Support both single event dict and bundle list
                events = data if isinstance(data, list) else [data]
                for ev in events:
                    self._apply_event_to_db(conn, ev)
                    loaded += 1
        self.render_views()
        return {"events_replayed": loaded, "db_path": str(self.db_path)}

    def render_views(self) -> None:
        data = self.query_active(include_pending=True)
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
            lines.append(f"- **[{item['fact_id']}] ({item['status']})** `{item['namespace']}` 范围=`{item['scope']}`: {json.dumps(item['payload'], ensure_ascii=False)}")
            if item["preconditions"]:
                lines.append(f"  - 适用前提：{item['preconditions']}")
            if item["falsification_condition"]:
                lines.append(f"  - 失效/可证伪条件：{item['falsification_condition']}")

        lines.extend(["", "## 临时与偶发情况（Ephemeral）", ""])
        if not data["ephemeral"]:
            lines.append("_暂无有效临时记录_")
        for item in data["ephemeral"]:
            lines.append(f"- **[{item['fact_id']}]** 失效于 `{item['valid_until']}`: {json.dumps(item['payload'], ensure_ascii=False)}")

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


def main():
    parser = argparse.ArgumentParser(description="Protected contract-validated memory store (v1.0).")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("rebuild", help="Rebuild SQLite DB and Markdown views from memory/events/*.json")

    p_rf = sub.add_parser("record-fact")
    p_rf.add_argument("--tier", required=True, choices=sorted(VALID_TIERS))
    p_rf.add_argument("--namespace", required=True)
    p_rf.add_argument("--entity-type", required=True)
    p_rf.add_argument("--entity-id", default=None)
    p_rf.add_argument("--schema-version", type=int, default=1)
    p_rf.add_argument("--scope", default="{}")
    p_rf.add_argument("--payload", required=True)
    p_rf.add_argument("--preconditions", default=None)
    p_rf.add_argument("--falsification", default=None)
    p_rf.add_argument("--valid-until", default=None)
    p_rf.add_argument("--actor", default="agent_proposal", choices=["agent_proposal", "tool_run", "trusted_user"])
    p_rf.add_argument("--user-quote", default=None, help="Required with --actor trusted_user: family member's verbatim words confirming this fact")
    p_rf.add_argument("--confirmed-by", default=None)
    p_rf.add_argument("--supersedes", default=None)
    p_rf.add_argument("--release-id", default="v1.0.0")

    p_sig = sub.add_parser("record-signal")
    p_sig.add_argument("--reason", required=True)
    p_sig.add_argument("--record", required=True)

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
    p_q.add_argument("--as-of", default=None)
    p_q.add_argument("--include-single-run", action="store_true")
    p_q.add_argument("--include-pending", action="store_true")

    p_pr = sub.add_parser("purge-release")
    p_pr.add_argument("--release-id", required=True)

    args = parser.parse_args()
    store = MemoryStore(Path(args.root))

    try:
        if args.cmd == "rebuild":
            out = store.rebuild()
        elif args.cmd == "record-fact":
            out = store.record_fact(
                tier=args.tier,
                namespace=args.namespace,
                entity_type=args.entity_type,
                payload_raw=args.payload,
                entity_id=args.entity_id,
                schema_version=args.schema_version,
                scope=loads_strict_json(args.scope),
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
            store.quarantine_signal(args.reason, loads_strict_json(args.record))
            out = {"status": "quarantined", "path": "memory/pending_signals.jsonl"}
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
                as_of_date=args.as_of,
                include_single_run=args.include_single_run,
                include_pending=args.include_pending,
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
