---
name: 04-sp-ads
description: 领星 SP 广告复查、多币种搜索词筛选、不兼容词隔离、拆组审批与台账记录。
---

# SP 广告复查与扩词工作流（04-sp-ads）

## 开工必做
1. 运行 `python tools/context_pack.py --namespace sp_ads --product-id <product_id> --site <site>` 拉取库存覆盖天数、毛利率、不兼容词及适用策略。
2. 若库存覆盖 `< 10` 天或处于季节末期，优先提示控预算防断货。

## 核心步骤
1. **确定性筛选与隔离**：运行 `python tools/sp_term_planner.py --terms <搜索词表> --product-id <product_id> --sku-prefix <前缀>`：
   - 自动识别 UK/EU 金额格式（如 `€1,23`），发现混币种立即停机（退出码 `2`）。
   - 严格分离 `eligible_terms`（唯一允许进建组草案的词）、`pending_review_terms`（超安全线或高点击待审词）与 `excluded_terms`（基于单品档案确认的不兼容词）。
   - 缺失订单列保持未知 `null`，绝不误报 0 单。
2. **只读审批预览**：必要时运行 `python views/render_approval.py --input <proposal.json> --output outputs/<name>.html` 生成带安全边界提示的只读审批页。
3. **人类拍板提交**：所有广告创建与调价由家人在领星后台确认提交，随后把实际生效回执写入 `memory/events/`。
