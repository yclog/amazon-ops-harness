#!/usr/bin/env python3
"""Generate a 5-page, 15-minute operational & engineering review brief (memory/views/REVIEW_INBOX.md)."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.memory_store import MemoryStore
from kernel.tool_runtime import get_health_summary, scrub_pii

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def build_digest(root: Path) -> dict:
    r = root.resolve()
    store = MemoryStore(r)
    health = get_health_summary(r)
    obs = store.query_observations(limit=500)
    exemplars = store.query_exemplars(confirmed_only=False)
    decisions = store.query_decisions()
    conflicts = store.get_conflicts()

    # Page 1: Coverage truthfulness assessment
    coverage_warnings = []
    if health["runs_total"] == 0 and len(obs) == 0:
        coverage_warnings.append("本期尚未采集到任何正式工具运行或观察事件——当前简报数据为空，不能据此判断系统没有问题。")
    if health["unfinished_runs"] > 0:
        coverage_warnings.append(f"有 {health['unfinished_runs']} 次运行中断未收尾（可能发生断电/超时）。")
    if health["artifacts_unmatched"] > 0:
        coverage_warnings.append(f"有 {health['artifacts_unmatched']} 份交付物未匹配到最终稿去向（可能被另存至未授权目录或弃用）。")
    if health["collector_errors"] > 0:
        coverage_warnings.append(f"有 {health['collector_errors']} 条采集健康异常（格式漂移/读取失败），请优先排查 collectors/。")
    if conflicts:
        coverage_warnings.append(f"有 {len(conflicts)} 条事件冲突/校验失败被隔离，已阻止污染正式记忆。")

    # Page 2: Priority issues grouped by independent task_id
    issue_tasks: dict[str, set[str]] = defaultdict(set)
    issue_samples: dict[str, list[str]] = defaultdict(list)
    for o in obs:
        otype = o["observation_type"]
        if otype in ("tool_failure_observed", "tool_anomaly_observed", "signal_quarantined"):
            key = f"{o['workflow_id']} | {otype}: {o['summary'][:80]}"
            tid = o.get("task_id") or o["obs_id"]
            issue_tasks[key].add(tid)
            sref = (o.get("details") or {}).get("dirty_sample_ref")
            if sref and sref not in issue_samples[key]:
                issue_samples[key].append(sref)

    top_issues = sorted(
        [
            {"issue": k, "independent_tasks": len(v), "sample_refs": issue_samples[k][:3]}
            for k, v in issue_tasks.items()
        ],
        key=lambda x: x["independent_tasks"],
        reverse=True,
    )[:5]

    # Page 3: Human semantic edits & exemplars
    edit_obs = [o for o in obs if o["observation_type"] == "artifact_change_observed"]
    unchanged_obs = [o for o in obs if o["observation_type"] == "artifact_unchanged_observed"]
    field_edit_counts: Counter = Counter()
    for eo in edit_obs:
        for d in (eo.get("details") or {}).get("sample_diffs", []):
            fld = d.get("field")
            if fld:
                field_edit_counts[f"{eo['workflow_id']}::{fld}"] += 1

    # Page 4: Decision execution & outcome separation (never assert fake causality!)
    dec_buckets = Counter()
    for d in decisions:
        st = d["status"]
        ost = d["outcome_status"]
        if st == "execution_verified" and ost == "observed":
            dec_buckets["executed_outcome_observed"] += 1
        elif st == "execution_verified" and ost == "confounded":
            dec_buckets["executed_confounded"] += 1
        elif st == "execution_verified":
            dec_buckets["executed_outcome_pending"] += 1
        elif ost == "insufficient_data":
            dec_buckets["insufficient_data"] += 1
        else:
            dec_buckets["unverified_execution"] += 1

    # Page 5: Unpreset requests & G01-G25 remaining
    unpreset = [o for o in obs if o["observation_type"] == "unpreset_request_observed"]
    deferred_grills = [o for o in obs if o["observation_type"] == "deferred_grill_observed"]
    oq_path = r / "memory" / "open_questions.md"
    oq_open = 0
    oq_done = 0
    if oq_path.exists():
        for ln in oq_path.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if s.startswith("- [ ]"):
                oq_open += 1
            elif s.startswith("- [x]") or s.startswith("- [X]"):
                oq_done += 1

    return {
        "health": health,
        "shared_events_count": len(obs),
        "conflicts_count": len(conflicts),
        "coverage_warnings": coverage_warnings,
        "top_issues": top_issues,
        "human_edit_events": len(edit_obs),
        "unchanged_observed_events": len(unchanged_obs),
        "top_edited_fields": [{"field": k, "count": v} for k, v in field_edit_counts.most_common(10)],
        "exemplars_count": len(exemplars),
        "confirmed_exemplars_count": sum(1 for e in exemplars if e["evidence_level"] == "confirmed"),
        "decision_buckets": dict(dec_buckets),
        "unpreset_requests": len(unpreset),
        "deferred_grills": len(deferred_grills),
        "open_questions": {"open": oq_open, "resolved": oq_done},
    }


def render_markdown(digest: dict) -> str:
    h = digest["health"]
    lines = [
        "# 实战复盘简报（REVIEW_INBOX — 自动生成，15 分钟看清下一步改什么）",
        "",
        "## 第一页：采集覆盖健康度（先看这份简报能不能信）",
        "",
        f"| 指标 | 数值 |",
        f"| --- | ---: |",
        f"| 已登记业务任务（task_id） | {h['tasks_registered']} |",
        f"| 正式工具运行（run_id） | {h['runs_total']} |",
        f"| 中断未收尾运行 | {h['unfinished_runs']} |",
        f"| 报错运行 / 业务告警运行 | {h['failed_runs']} / {h['anomaly_runs']} |",
        f"| 已登记交付物 / 已匹配 / 未匹配 | {h['artifacts_registered']} / {h['artifacts_matched']} / {h['artifacts_unmatched']} |",
        f"| 本机客户端对话观察（仅留本机） | {h['local_dialogue_observations']} |",
        f"| 采集器异常/格式漂移 | {h['collector_errors']} |",
        f"| 已脱敏共享观察事件 | {digest['shared_events_count']} |",
        f"| 隔离的冲突/非法事件 | {digest['conflicts_count']} |",
        "",
    ]
    if digest["coverage_warnings"]:
        lines.append("> **覆盖度提示：**")
        for w in digest["coverage_warnings"]:
            lines.append(f"> - {w}")
        lines.append("")

    lines.extend(["## 第二页：优先修复的 Top 5 问题（按独立任务计数）", ""])
    if not digest["top_issues"]:
        lines.append("_暂无故障或业务告警观察_")
    else:
        for i, it in enumerate(digest["top_issues"], 1):
            refs = f"（本机切片：{', '.join(it['sample_refs'])}）" if it["sample_refs"] else ""
            lines.append(f"{i}. **{it['issue']}** — 涉及 {it['independent_tasks']} 个独立任务 {refs}")
    lines.append("")

    lines.extend([
        "## 第三页：家人真实手改与样板资产",
        "",
        f"- 语义修改观察事件：`{digest['human_edit_events']}` 条（零修改观察：`{digest['unchanged_observed_events']}` 条——**绝不自动当作标杆**）",
        f"- 样板与避坑库：共 `{digest['exemplars_count']}` 条（其中家人明确确认：`{digest['confirmed_exemplars_count']}` 条）",
    ])
    if digest["top_edited_fields"]:
        lines.append("- 高频手改字段：")
        for tf in digest["top_edited_fields"]:
            lines.append(f"  - `{tf['field']}`：{tf['count']} 次")
    lines.append("")

    db = digest["decision_buckets"]
    lines.extend([
        "## 第四页：决策执行与商业结果追踪（严禁伪因果）",
        "",
        f"- 已核验执行且结果成熟（无已知混杂）：`{db.get('executed_outcome_observed', 0)}`",
        f"- 已核验执行但存在混杂因素（改价/断货/他组调价）：`{db.get('executed_confounded', 0)}`",
        f"- 已核验执行、结果待成熟：`{db.get('executed_outcome_pending', 0)}`",
        f"- 尚未确认实际执行：`{db.get('unverified_execution', 0)}`",
        f"- 报表缺失/数据不足：`{db.get('insufficient_data', 0)}`",
        "",
        "## 第五页：预设外新流程候选与历史盲区进展",
        "",
        f"- 预设外新需求观察：`{digest['unpreset_requests']}` 条",
        f"- 急活挂起的 Grill 分支：`{digest['deferred_grills']}` 条",
        f"- G01–G25 口径台账：已解决 `{digest['open_questions']['resolved']}` / 待决 `{digest['open_questions']['open']}`",
    ])
    return "\n".join(lines).rstrip() + "\n"


def export_sanitized_bundle(root: Path, digest: dict, md: str, export_dir: Path) -> None:
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "digest.md").write_text(md, encoding="utf-8")
    (export_dir / "summary.json").write_text(json.dumps(scrub_pii(digest), ensure_ascii=False, indent=2), encoding="utf-8")
    store = MemoryStore(root)
    obs = store.query_observations(limit=500)
    (export_dir / "semantic_diffs.json").write_text(
        json.dumps(scrub_pii([o for o in obs if o["observation_type"] == "artifact_change_observed"]), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (export_dir / "failures.json").write_text(
        json.dumps(scrub_pii([o for o in obs if o["observation_type"] in ("tool_failure_observed", "tool_anomaly_observed")]), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (export_dir / "decision_outcomes.json").write_text(
        json.dumps(scrub_pii(store.query_decisions()), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description="Generate 5-page review digest (REVIEW_INBOX.md).")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--export-dir", default=None, help="Optional sanitized review-export/ bundle for Mac review")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    digest = build_digest(root)
    md = render_markdown(digest)
    out_md = root / "memory" / "views" / "REVIEW_INBOX.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8")

    if args.export_dir:
        export_sanitized_bundle(root, digest, md, Path(args.export_dir).resolve())

    if args.json:
        print(json.dumps(digest, ensure_ascii=False, indent=2))
    else:
        print(md)


if __name__ == "__main__":
    main()
