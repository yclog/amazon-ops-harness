---
name: 01-selection
description: Amazon 欧洲站精铺选品初筛、双轨利润测算与 1688 报价评估。
---

# 选品工作流（01-selection）

## 开工必做
1. 运行 `python tools/context_pack.py --namespace selection` 拉取最新有效策略与未决问题。
2. 若撞上禁用类目（G06）、ABA/CPC 口径（G07）、报价计量单位（G10），按 `98-business-grill` 逐轮问清。

## 核心步骤
1. **精确 ASIN 对齐**：分开子体、商品行父体与去重父体，绝不混批累加不同分析批次。
2. **双轨利润与门槛**：
   - 估算模型与实际 1688 报价分开记录，严格 `< 60` 元符合默认采购门槛（`= 60` 需人工例外，未知标“待询价”）；列出试单货款测算。
   - **原始表只读**，缺成本保留缺口，绝不补 0 瞎算。
3. **建档联动**：拍板入选研究/试单后，通过 `kernel/memory_store.py record-fact --tier product_fact --namespace product --entity-type identity` 创建永久 `product_id`（即使尚无 ASIN）。
