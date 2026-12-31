"""Authorization ledger separating casual remarks & explicit refusals from long-term workflow overrides (S05, R06-R10, P0-05)."""

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kernel.memory_store import MemoryStore

VALID_INTENTS = {"one_off_exception", "parameter_tuning", "bug_fix", "workflow_override"}
CASUAL_PHRASES = {
    "行", "好", "好的", "可以", "都可以", "你看着办", "先这样",
    "按新的来", "这次就这么弄", "别再问我了", "随便", "ok", "yes", "sure",
}
EXPLICIT_OVERRIDE_TOKENS = ("CONFIRM_LONG_TERM_OVERRIDE", "以后长期替换", "以后都这样")

# Explicit refusal / quoting / non-consent patterns that MUST block override authorization (P0-05 / C17)
NEGATION_OR_QUOTE_PATTERNS = (
    r"不(?:要|用|行|同意|批准|认可|允许|替换|算)",
    r"没(?:有)?同意",
    r"拒绝",
    r"取消",
    r"别(?:这么|这样|以后|替换|改)",
    r"不是(?:同意|长期)",
    r"只是引用",
    r"仅仅引用",
    r"举例",
    r"不要以后",
    r"\b(?:do\s+not|don't|not\s+approved|reject|deny|cancel|no\s+override)\b",
)


class AuthorizationError(PermissionError):
    """Raised when an unverified, casual, negated, quoted, or agent-forged authorization attempts a workflow override."""


def _strip_punct(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?；;:：\"'‘’“”]+", "", text).strip().lower()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def is_negated_or_quoted(user_text: str) -> bool:
    raw = user_text.strip()
    low = raw.lower()
    for pat in NEGATION_OR_QUOTE_PATTERNS:
        if re.search(pat, low):
            return True
    # Reject tokens that ONLY appear wrapped inside quotation marks (quoted reference, not active consent)
    for tok in EXPLICIT_OVERRIDE_TOKENS:
        if tok in raw:
            unquoted = re.sub(r"[“\"'‘][^”\"'’]*[”\"'’]", "", raw)
            if tok not in unquoted:
                return True
    return False


def is_casual_phrase(user_text: str) -> bool:
    if is_negated_or_quoted(user_text):
        return True
    norm = _strip_punct(user_text)
    if any(tok.lower().replace("_", "") in norm.replace("_", "") for tok in EXPLICIT_OVERRIDE_TOKENS):
        return False
    return norm in {_strip_punct(p) for p in CASUAL_PHRASES} or len(norm) <= 4


def has_explicit_override_token(user_text: str) -> bool:
    raw = user_text.strip()
    if not raw or is_negated_or_quoted(raw):
        return False
    return any(tok in raw for tok in EXPLICIT_OVERRIDE_TOKENS)


def scan_override_impact(root: Path, workflow_id: str, deprecated_terms: list[str]) -> list[dict[str, str]]:
    """Scan ROUTER, skills, workflow manifests, and memory views for lingering repealed procedural text."""
    hits: list[dict[str, str]] = []
    if not deprecated_terms:
        return hits

    scan_targets = [
        root / "ROUTER.md",
        root / "evals" / "workflows" / "manifest.json",
    ]
    skills_dir = root / ".agents" / "skills"
    if skills_dir.exists():
        scan_targets.extend(sorted(skills_dir.rglob("*.md")))
    views_dir = root / "memory" / "views"
    if views_dir.exists():
        scan_targets.extend(sorted(views_dir.glob("*.md")))
    events_dir = root / "memory" / "events"
    if events_dir.exists():
        scan_targets.extend(sorted(events_dir.glob("*.json")))

    for path in scan_targets:
        if not path.exists() or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for term in deprecated_terms:
            if term and term in text:
                hits.append({
                    "workflow_id": workflow_id,
                    "path": str(path.relative_to(root)),
                    "term": term,
                })
    return hits


def authorize_workflow_override(
    *,
    root: Path,
    workflow_id: str,
    intent: str,
    actor_source: str,
    user_confirmation_text: str,
    new_definition_summary: str,
    repealed_capabilities: list[str],
    retained_capabilities: list[str],
    deprecated_terms: list[str] | None = None,
    base_policy_version: int = 1,
) -> dict[str, Any]:
    if intent not in VALID_INTENTS:
        raise AuthorizationError(f"Unknown intent: {intent!r}")
    if intent != "workflow_override":
        raise AuthorizationError(f"Intent {intent!r} does NOT authorize replacing workflow capabilities")
    if actor_source != "trusted_user":
        raise AuthorizationError(f"Untrusted actor_source {actor_source!r}: models/collectors cannot self-authorize workflow_override (R10)")
    if is_negated_or_quoted(user_confirmation_text):
        raise AuthorizationError(
            f"Confirmation text {user_confirmation_text!r} contains explicit refusal or quoted token; override denied (P0-05/C17)"
        )
    if is_casual_phrase(user_confirmation_text) or not has_explicit_override_token(user_confirmation_text):
        raise AuthorizationError(
            f"Confirmation text {user_confirmation_text!r} lacks explicit long-term override consent (R06)"
        )

    store = MemoryStore(root)
    override_id = f"ovr_{uuid.uuid4().hex[:10]}"
    new_policy_version = base_policy_version + 1
    impact_hits = scan_override_impact(root, workflow_id, deprecated_terms or [])

    event_payload = {
        "override_id": override_id,
        "workflow_id": workflow_id,
        "intent": intent,
        "user_confirmation_text": user_confirmation_text,
        "new_definition_summary": new_definition_summary,
        "repealed_capabilities": repealed_capabilities,
        "retained_capabilities": retained_capabilities,
        "base_policy_version": base_policy_version,
        "new_policy_version": new_policy_version,
        "impact_hits": impact_hits,
        "authorized_at": _now_iso(),
    }
    ev = store._write_event_file("workflow_override_authorized", "trusted_user", event_payload)
    with store._connect() as conn:
        store._apply_event_to_db(conn, ev)
    return {**event_payload, "event_id": ev["event_id"]}


def get_authorized_override_ids(root: Path) -> dict[str, dict[str, Any]]:
    """Return map of override_id -> payload for all valid trusted_user workflow overrides."""
    events_dir = root / "memory" / "events"
    overrides: dict[str, dict[str, Any]] = {}
    if not events_dir.exists():
        return overrides
    for ef in sorted(events_dir.glob("*.json")):
        try:
            data = json.loads(ef.read_text(encoding="utf-8"))
        except Exception:
            continue
        events = data if isinstance(data, list) else [data]
        for ev in events:
            if ev.get("event_type") == "workflow_override_authorized" and ev.get("actor_source") == "trusted_user":
                payload = ev.get("payload", {})
                conf_text = str(payload.get("user_confirmation_text", ""))
                if not has_explicit_override_token(conf_text):
                    continue
                oid = payload.get("override_id")
                if oid:
                    overrides[oid] = payload
    return overrides
