---
name: 05-restock
description: 亚马逊备货缺口测算、重复表头与未缓存公式拦截、防待调仓二次扣减、季节品隔离。
---

# 备货与库存预警工作流（05-restock）

## 开工必做
1. 运行 `python tools/context_pack.py --namespace restock` 拉取最新备货策略与未决问题（G24/G25）。

## 核心步骤
1. **确定性算账**：运行 `python tools/restock_calc.py --input <领星表>`：
   - 发现重复匹配表头（如两列 `可用库存`）立即停机报歧义（退出码 `2`）。
   - 缺失可用库存或 Excel 含未缓存公式时保持 `null` 并强制隔离，绝不静默补 `0`。
   - 严格按 `(store, site, asin)` 聚合（保证行顺序不变），消除待调仓重复扣减。
   - **分开输出**：`eligible_qty`（允许进入常规采购汇总）、`review_required_qty`（季节品、销量暴涨、库存冲突/缺失等需人工核定项）、`raw_gap`（理论缺口）。
2. **状态联动**：核实后的 `days_of_cover` 与 `available_stock_units` 可通过 `memory_store.py record-snapshot` 回写单品快照供广告模块预警。
