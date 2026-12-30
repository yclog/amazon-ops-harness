---
name: 02-listing
description: 亚马逊精铺 Listing 生产、五点/长描迭代、人工字段锁保护与 HTML 字节校验。
---

# Listing 生产工作流（02-listing）

## 执行前必读
1. `knowledge/candidates/ACTIVE.md`（最新热生效纠偏，优先遵守）
2. `knowledge/rules/listing_rules.md`
3. `knowledge/examples/listing_good_bad.md`（优先对齐她认可的五点分工与反例）
4. `products/<ASIN>/facts.md`（若已建档）
5. 修改任何 Excel 时必须遵守 `.agents/skills/xlsx-safe/SKILL.md`。

## 核心步骤
1. **建立本品事实表**：从产品图、1688 规格选项、已知差异和 1–3 个同款竞品建立本品事实；严禁把上一款商品或竞品未证实的参数当作本品事实。
2. **信息缺口集中快问（L1）**：若缺关键规格（电压、功率、接口、配件数量、兼容范围），仅用 1 轮问清 3–5 个关键问题，并附一段可直接复制发 1688 客服的短问句；资料齐则直接成稿。
3. **成稿与修改（强字段保护）**：
   - 交付包含：Title、Item Highlights、5 条 Bullet Points、三段式 Description（参数清单 → How to Use → Important Notes）、Search Terms、中文对照、实际埋词表、SP 建议广告词。
   - **回填 Excel 前必须调用 `tools/excel_guard.py`** 锁定家人已手改的单元格（如 `U3`/`V3`），修改后自动输出前后 Diff，绝不覆盖人工心血。
4. **确定性 HTML 与长度校验**：
   - 必须运行 `tools/html_validator.py` 将长描转为 `<p>...</p>` HTML，精确核对 Title/Highlights 字符数、长描 HTML 字符数与 Search Terms UTF-8 字节数（防漏掉 Important Notes 或超限）。
5. **无感纠偏**：若家人说“五点奇怪/不够清晰”或给出范例，立刻按要求重写并触发 `99-silent-rsi` 记录配对正反例。
