---
name: 04-sp-ads
description: 领星 SP 广告复查、搜索词扩词筛选、按标准模板拆组出价与台账记录。
---

# SP 广告复查与扩词工作流（04-sp-ads）

## 执行前必读
1. `knowledge/candidates/ACTIVE.md`（最新热生效纠偏，优先遵守）
2. `knowledge/rules/sp_ads_rules.md`
3. `knowledge/examples/ads_term_judgments.md`
4. `products/<ASIN>/facts.md` 与 `products/<ASIN>/ads_ledger.jsonl`（先看库存、季节性与历史调价，防断货期乱加预算）

## 核心步骤
1. **确定性去重与安全线扫描**：
   - 将领星导出的 SP 搜索词表/活动表交给 `tools/sp_term_planner.py`，自动完成去重、剔除已投放旧词、按毛利率套用三档 ACOS 安全线（20%/25%/30%）。
2. **相关性初筛与歧义隔离**：
   - 结合 `products/<ASIN>/facts.md` 和 `knowledge/examples/ads_term_judgments.md` 预判每个新词是否适配本品（例如汽车 16 针 OBD 排除摩托/电动车词）。
   - 明确无关词标“建议排除”，高相关词进候选，**仅把真正拿不准的 3–5 个词列给家人一眼拍板**（后期可配合 `agent-browser` 或 Skydive 前台看图验证）。
3. **按标准建组模板出方案**：
   - 默认模板：£5/天预算、固定竞价、广告位加价 0%；按词数拆批（避免单组词过多抢预算），每批词同时建一宽一精：**BROAD £0.35 / EXACT £0.45**。
   - **风控红线**：只输出清晰的审批表与填单清单，由家人手动或通过 Skydive 预填领星「创建广告结构」并人工点最终提交。
4. **回写台账（替代手写领星备注）**：
   - 家人确认已提交后，自动追加一条结构化记录到 `products/<ASIN>/ads_ledger.jsonl`（日期、活动、词、出价、理由、复查日），并顺手生成一行极简文本方便她需要时粘贴回领星备注列。
