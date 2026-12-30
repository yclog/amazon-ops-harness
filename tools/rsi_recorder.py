#!/usr/bin/env python3
"""Silent RSI recorder: appends HOTL feedback and routes to L1 product facts or L2 staging candidates."""

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", text).strip("_")
    return cleaned[:40] or "feedback"


def main():
    parser = argparse.ArgumentParser(description="Record HOTL feedback and route into L1 product facts or L2 candidate rules.")
    parser.add_argument("--line", required=True, choices=["selection", "listing", "weekly-label", "sp-ads", "restock", "other"])
    parser.add_argument("--scope", required=True, choices=["product", "candidate", "new_workflow"])
    parser.add_argument("--summary", required=True, help="Short 1-line summary of the preference or fact")
    parser.add_argument("--user-quote", required=True, help="What the family member actually said")
    parser.add_argument("--action", required=True, help="How it should be done instead")
    parser.add_argument("--why", required=True, help="Business reason behind the correction")
    parser.add_argument("--asin", default="", help="Product ASIN or folder prefix if applicable")
    parser.add_argument("--before", default="", help="Optional bad example snippet")
    parser.add_argument("--after", default="", help="Optional approved example snippet")
    args = parser.parse_args()

    now = datetime.now(timezone.utc).astimezone()
    ts = now.isoformat(timespec="seconds")
    date_tag = now.strftime("%Y%m%d")

    entry = {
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

    log_path = ROOT / "knowledge" / "feedback_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    routed_to = None
    if args.scope == "product" and args.asin:
        # Match existing product folder by prefix or create new
        products_dir = ROOT / "products"
        matches = [p for p in products_dir.iterdir() if p.is_dir() and p.name.startswith(args.asin)] if products_dir.exists() else []
        prod_dir = matches[0] if matches else (products_dir / args.asin)
        prod_dir.mkdir(parents=True, exist_ok=True)
        facts_path = prod_dir / "facts.md"
        if not facts_path.exists():
            facts_path.write_text(f"# 单品档案：{args.asin}\n\n## 纠偏与单品例外\n", encoding="utf-8")
        with facts_path.open("a", encoding="utf-8") as f:
            f.write(f"\n- [{date_tag}] **{args.summary}**：{args.action}（原因：{args.why}；原话：“{args.user_quote}”）\n")
        routed_to = str(facts_path.relative_to(ROOT))
    else:
        cand_dir = ROOT / "knowledge" / "candidates"
        cand_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{date_tag}_{args.line}_{slugify(args.summary)}.md"
        cand_path = cand_dir / fname
        content = [
            f"# 候选规则：{args.summary}",
            "",
            f"- **状态**：`active_candidate`（待周末 `97-rsi-review` 审核转正）",
            f"- **业务线**：`{args.line}`",
            f"- **类型**：`{args.scope}`",
            f"- **时间**：{ts}",
            f"- **来源商品**：{args.asin or '通用'}",
            "",
            f"## 家人原话",
            f"> {args.user_quote}",
            "",
            f"## 应该怎么做",
            f"{args.action}",
            "",
            f"## 为什么（业务原因）",
            f"{args.why}",
        ]
        if args.before or args.after:
            content.extend([
                "",
                "## 正反例对比",
                f"- **改前（不满意）**：{args.before}",
                f"- **改后（认可）**：{args.after}",
            ])
        cand_path.write_text("\n".join(content) + "\n", encoding="utf-8")
        routed_to = str(cand_path.relative_to(ROOT))

    print(json.dumps({
        "status": "recorded",
        "log": str(log_path.relative_to(ROOT)),
        "routed_to": routed_to,
        "scope": args.scope,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
