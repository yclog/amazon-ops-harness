#!/usr/bin/env python3
"""Silent RSI recorder with instant ACTIVE.md compilation, one-click demote ('仅本次'), and promote."""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent

LINE_LABELS = {
    "selection": "01-选品 (selection)",
    "listing": "02-Listing (listing)",
    "weekly-label": "03-周打标 (weekly-label)",
    "sp-ads": "04-SP 广告 (sp-ads)",
    "restock": "05-备货 (restock)",
    "other": "新流程 / 通用 (other)",
}

RULE_FILES = {
    "selection": "selection_rules.md",
    "listing": "listing_rules.md",
    "weekly-label": "weekly_label_rules.md",
    "sp-ads": "sp_ads_rules.md",
    "restock": "restock_rules.md",
}


def now_iso() -> tuple[str, str]:
    now = datetime.now(timezone.utc).astimezone()
    return now.isoformat(timespec="seconds"), now.strftime("%Y%m%d")


def slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", text).strip("_")
    return cleaned[:32] or "rule"


def next_candidate_id(root: Path) -> str:
    log_path = root / "knowledge" / "feedback_log.jsonl"
    max_num = 0
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                cid = str(obj.get("id", ""))
                m = re.match(r"^C(\d+)$", cid)
                if m:
                    max_num = max(max_num, int(m.group(1)))
            except Exception:
                continue
    cand_dir = root / "knowledge" / "candidates"
    if cand_dir.exists():
        for p in cand_dir.glob("C*.json"):
            m = re.match(r"^C(\d+)_", p.name)
            if m:
                max_num = max(max_num, int(m.group(1)))
    return f"C{max_num + 1:03d}"


def append_log(root: Path, entry: dict):
    log_path = root / "knowledge" / "feedback_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def append_product_fact(root: Path, asin: str, date_tag: str, summary: str, action: str, why: str, user_quote: str) -> str:
    products_dir = root / "products"
    products_dir.mkdir(parents=True, exist_ok=True)
    matches = [p for p in products_dir.iterdir() if p.is_dir() and p.name.startswith(asin)]
    prod_dir = matches[0] if matches else (products_dir / asin)
    prod_dir.mkdir(parents=True, exist_ok=True)
    facts_path = prod_dir / "facts.md"
    if not facts_path.exists():
        facts_path.write_text(f"# 单品档案：{asin}\n\n## 纠偏与单品例外（L1 记忆，仅限本品）\n", encoding="utf-8")
    with facts_path.open("a", encoding="utf-8") as f:
        f.write(f"\n- [{date_tag}] **{summary}**：{action}（原因：{why}；原话：“{user_quote}”）\n")
    return str(facts_path.relative_to(root))


def rebuild_active_index(root: Path) -> int:
    cand_dir = root / "knowledge" / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(cand_dir.glob("C*.json")):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if obj.get("status") == "active_candidate":
                items.append(obj)
        except Exception:
            continue

    lines = [
        "# 热生效候选规则索引（ACTIVE · 由 tools/rsi_recorder.py 自动维护）",
        "",
        "> **强制读取**：本文件包含家人最近纠偏但尚未周末转正的偏好，**优先级高于旧规则中的默认猜测**（除非与单品 `products/<ASIN>/facts.md` 冲突）。请勿手动编辑本文件，统一通过 `tools/rsi_recorder.py` 更新。",
        "",
    ]

    if not items:
        lines.append("_当前暂无待转正候选规则。家人日常纠偏将自动写入此处并立即生效。_")
    else:
        grouped: dict[str, list[dict]] = {}
        for item in items:
            grouped.setdefault(item.get("line", "other"), []).append(item)
        for line_key in ["selection", "listing", "weekly-label", "sp-ads", "restock", "other"]:
            group = grouped.get(line_key)
            if not group:
                continue
            lines.append(f"## {LINE_LABELS.get(line_key, line_key)}")
            lines.append("")
            for item in group:
                tag = "【新流程候选】" if item.get("scope") == "new_workflow" else ""
                lines.append(f"- **`[{item['id']}]` {tag}{item['summary']}**：{item['action']}")
                lines.append(f"  - 原因：{item['why']}（来源：{item.get('asin') or '通用'}，{item['timestamp'][:10]}）")
                if item.get("before") or item.get("after"):
                    lines.append(f"  - 对比：改前 `{item.get('before', '')}` → 改后 `{item.get('after', '')}`")
            lines.append("")

    active_path = cand_dir / "ACTIVE.md"
    active_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return len(items)


def find_candidate_file(root: Path, cid: str) -> Path | None:
    cand_dir = root / "knowledge" / "candidates"
    if not cand_dir.exists():
        return None
    matches = sorted(cand_dir.glob(f"{cid}_*.json"))
    return matches[0] if matches else None


def cmd_record(args):
    root = Path(args.root).resolve()
    ts, date_tag = now_iso()
    cid = next_candidate_id(root)

    entry = {
        "event": "record",
        "id": cid,
        "timestamp": ts,
        "line": args.line,
        "scope": args.scope,
        "asin": args.asin,
        "summary": args.summary,
        "user_quote": args.user_quote,
        "action": args.action,
        "why": args.why,
        "before": args.before,
        "after": args.after,
    }
    append_log(root, entry)

    routed_to = None
    active_count = None
    if args.scope == "product" and args.asin:
        routed_to = append_product_fact(root, args.asin, date_tag, args.summary, args.action, args.why, args.user_quote)
    else:
        cand_dir = root / "knowledge" / "candidates"
        cand_dir.mkdir(parents=True, exist_ok=True)
        cand_file = cand_dir / f"{cid}_{args.line}_{slugify(args.summary)}.json"
        cand_obj = {**entry, "status": "active_candidate"}
        cand_file.write_text(json.dumps(cand_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        routed_to = str(cand_file.relative_to(root))
        active_count = rebuild_active_index(root)

    print(json.dumps({
        "status": "recorded",
        "id": cid,
        "scope": args.scope,
        "routed_to": routed_to,
        "active_index_updated": active_count is not None,
        "active_candidate_count": active_count,
    }, ensure_ascii=False, indent=2))


def cmd_demote(args):
    root = Path(args.root).resolve()
    ts, date_tag = now_iso()
    cand_file = find_candidate_file(root, args.id)
    if not cand_file:
        print(json.dumps({"error": f"Candidate {args.id} not found"}, ensure_ascii=False))
        sys.exit(1)

    obj = json.loads(cand_file.read_text(encoding="utf-8"))
    cand_file.unlink()
    active_count = rebuild_active_index(root)

    asin = args.asin or obj.get("asin", "")
    moved_to = None
    if asin:
        moved_to = append_product_fact(
            root, asin, date_tag,
            f"{obj['summary']}（仅本次/单品）",
            obj["action"],
            args.reason or obj["why"],
            obj["user_quote"],
        )

    append_log(root, {
        "event": "demote_one_off",
        "id": args.id,
        "timestamp": ts,
        "asin": asin,
        "reason": args.reason or "用户回复仅本次有效",
        "moved_to": moved_to,
    })

    print(json.dumps({
        "status": "demoted",
        "id": args.id,
        "moved_to_product_facts": moved_to,
        "active_candidate_count": active_count,
    }, ensure_ascii=False, indent=2))


def cmd_promote(args):
    root = Path(args.root).resolve()
    ts, date_tag = now_iso()
    cand_file = find_candidate_file(root, args.id)
    if not cand_file:
        print(json.dumps({"error": f"Candidate {args.id} not found"}, ensure_ascii=False))
        sys.exit(1)

    obj = json.loads(cand_file.read_text(encoding="utf-8"))
    cand_file.unlink()
    active_count = rebuild_active_index(root)

    rule_rel = None
    if args.append_rule:
        line = obj.get("line", "")
        rfile = RULE_FILES.get(line)
        if rfile:
            rpath = root / "knowledge" / "rules" / rfile
            rpath.parent.mkdir(parents=True, exist_ok=True)
            with rpath.open("a", encoding="utf-8") as f:
                f.write(f"\n- **[{date_tag} · {obj['id']}] {obj['summary']}**：{obj['action']}（原因：{obj['why']}）\n")
            rule_rel = str(rpath.relative_to(root))

    append_log(root, {
        "event": "promote",
        "id": args.id,
        "timestamp": ts,
        "line": obj.get("line"),
        "appended_to_rule": rule_rel,
    })

    print(json.dumps({
        "status": "promoted",
        "id": args.id,
        "appended_to_rule": rule_rel,
        "active_candidate_count": active_count,
    }, ensure_ascii=False, indent=2))


def cmd_list_active(args):
    root = Path(args.root).resolve()
    cand_dir = root / "knowledge" / "candidates"
    items = []
    if cand_dir.exists():
        for p in sorted(cand_dir.glob("C*.json")):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if obj.get("status") == "active_candidate":
                    items.append(obj)
            except Exception:
                continue
    print(json.dumps({"count": len(items), "active_candidates": items}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Silent RSI recorder with instant ACTIVE.md hot-apply, demote, and promote.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="Harness root directory (defaults to repo root)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", help="Record feedback into L1 product facts or L2 ACTIVE.md hot candidates")
    p_rec.add_argument("--line", required=True, choices=["selection", "listing", "weekly-label", "sp-ads", "restock", "other"])
    p_rec.add_argument("--scope", required=True, choices=["product", "candidate", "new_workflow"])
    p_rec.add_argument("--summary", required=True)
    p_rec.add_argument("--user-quote", required=True)
    p_rec.add_argument("--action", required=True)
    p_rec.add_argument("--why", required=True)
    p_rec.add_argument("--asin", default="")
    p_rec.add_argument("--before", default="")
    p_rec.add_argument("--after", default="")
    p_rec.set_defaults(func=cmd_record)

    p_dem = sub.add_parser("demote", help="Revert a hot candidate when user says '仅本次' and optionally move to L1 product facts")
    p_dem.add_argument("--id", required=True, help="Candidate ID, e.g. C001")
    p_dem.add_argument("--asin", default="", help="Optional ASIN to store as one-off product note")
    p_dem.add_argument("--reason", default="", help="Reason for demotion")
    p_dem.set_defaults(func=cmd_demote)

    p_pro = sub.add_parser("promote", help="Promote a validated candidate out of staging during weekly RSI review")
    p_pro.add_argument("--id", required=True, help="Candidate ID, e.g. C001")
    p_pro.add_argument("--append-rule", action="store_true", help="Also append formatted bullet to knowledge/rules/<line>_rules.md")
    p_pro.set_defaults(func=cmd_promote)

    p_list = sub.add_parser("list-active", help="List all active hot-applied candidates")
    p_list.set_defaults(func=cmd_list_active)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
