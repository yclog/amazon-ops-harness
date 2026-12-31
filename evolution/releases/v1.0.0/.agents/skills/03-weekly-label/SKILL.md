---
name: 03-weekly-label
description: 亚马逊在售商品周打标（B1–B4）、30 天复核、空白与特殊标签隔离。
---

# ASIN 周打标工作流（03-weekly-label）

## 开工必做
1. 运行 `python tools/context_pack.py --namespace weekly_label` 拉取最新有效打标策略与异常口径。
2. 若需改写导入工作簿，遵守 `.agents/skills/xlsx-safe/SKILL.md`。

## 核心步骤
1. **确定性脚本判定**：运行 `python tools/weekly_labeler.py --input-7d <7天表> --input-30d <30天表>`：
   - 严格按 `(store, site, asin)` 匹配，重复主键立即停机（退出码 `2`）。
   - 空白原标签必须隔离进入 `needs_review=True`（G16），绝不视为清除。
   - 特殊标签（`铺货-B4`、新品、节日、已下架）原样保留（G17）。
   - B1–B3 严格按未舍入原始浮点精度判定。
2. **状态联动**：把核实后的新标签与 30 天毛利率经 `kernel/memory_store.py record-snapshot` 写回单品派生快照（打上 `release_id`），供下游广告与备货直接读取。
3. **如家人决定彻底更换分级体系**：启动 `98-business-grill` + `workflow_override`，仅归档旧分档能力，继续保留空白标签保护与精度校验。
