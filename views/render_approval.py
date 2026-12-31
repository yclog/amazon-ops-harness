#!/usr/bin/env python3
"""Declarative read-only HTML approval renderer bound strictly to structured proposal JSON."""

import argparse
import html
import json
from pathlib import Path


def render_html(proposal: dict) -> str:
    title = html.escape(str(proposal.get("sku_prefix") or proposal.get("title") or "审批提案"))
    summary_json = html.escape(json.dumps(proposal.get("summary", {}), ensure_ascii=False, indent=2))
    rows_html = []

    if "campaigns" in proposal:
        for camp in proposal.get("campaigns", []):
            kws = ", ".join(html.escape(k) for k in camp.get("keywords", []))
            rows_html.append(
                f"<tr><td>{html.escape(camp['campaign_name'])}</td>"
                f"<td>{html.escape(camp['match_type'])}</td>"
                f"<td>{camp.get('default_bid', camp.get('default_bid_gbp'))} {html.escape(str(camp.get('currency') or '币种待确认'))}</td>"
                f"<td>{camp.get('daily_budget', camp.get('daily_budget_gbp'))} {html.escape(str(camp.get('currency') or '币种待确认'))}</td>"
                f"<td>{kws}</td></tr>"
            )
        headers = "<th>活动名</th><th>匹配</th><th>出价</th><th>日预算</th><th>词列表</th>"
    else:
        for item in proposal.get("items", []):
            rows_html.append(
                f"<tr><td>{html.escape(str(item.get('site', '')))}</td>"
                f"<td>{html.escape(str(item.get('asin', '')))}</td>"
                f"<td>{html.escape(str(item.get('eligible_qty', item.get('new_label', ''))))}</td>"
                f"<td>{html.escape(str(item.get('review_required_qty', item.get('needs_review', ''))))}</td>"
                f"<td>{html.escape(str(item.get('gate_reasons', item.get('reason', ''))))}</td></tr>"
            )
        headers = "<th>站点</th><th>ASIN</th><th>可执行/新标</th><th>待复核</th><th>原因/门禁</th>"

    body_rows = "\n".join(rows_html) if rows_html else "<tr><td colspan='5'>无记录</td></tr>"
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>审批预览 — {title}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px; color: #1f2937; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 16px; }}
  th, td {{ border: 1px solid #d1d5db; padding: 8px 10px; text-align: left; font-size: 13px; }}
  th {{ background: #f3f4f6; }}
  pre {{ background: #f9fafb; border: 1px solid #e5e7eb; padding: 12px; font-size: 12px; }}
  .notice {{ background: #fef3c7; border-left: 4px solid #f59e0b; padding: 10px 14px; margin: 12px 0; }}
</style>
</head>
<body>
  <h1>审批预览（只读草案）：{title}</h1>
  <div class="notice"><strong>安全边界：</strong>本页面仅用于人工核对，绝不自动向领星或亚马逊后台提交写操作。</div>
  <pre>{summary_json}</pre>
  <table>
    <thead><tr>{headers}</tr></thead>
    <tbody>{body_rows}</tbody>
  </table>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="Render structured proposal JSON into a read-only HTML approval page.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    out_p = Path(args.output)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(render_html(data), encoding="utf-8")
    print(json.dumps({"status": "ok", "output": str(out_p)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
