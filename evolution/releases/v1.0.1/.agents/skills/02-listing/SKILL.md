---
name: 02-listing
description: 亚马逊精铺 Listing 生产、人工字段锁保护、HTML 转换校验与文案审美迭代。
---

# Listing 生产工作流（02-listing）

## 开工必做
1. 运行 `python tools/context_pack.py --namespace listing --product-id <product_id>` 拉取本品客观规格、人工锁定格（`locked_cells`）与适用文案策略。
2. 改写任何 Excel 必须遵守 `.agents/skills/xlsx-safe/SKILL.md`。

## 核心步骤
1. **一物一事实**：从产品图、1688 规格与竞品建立本品事实；严禁把竞品未证实的认证/材质或旧品参数带入本品。
2. **缺口集中 Grill**：若关键规格缺失，用 `98-business-grill` 一次性问清（附可发 1688 客服的短问句）。
3. **成稿与硬保护回填**：
   - 回填工作簿前先用 `tools/excel_guard.py snapshot` 备份，再用 `patch --lock ...` 锁定人工已改字段（规范化坐标防 `$U$3` / `U03` 绕过）。
   - 长描交付前必跑 `tools/html_validator.py`（检查非空正文、HTML 字符与 Search Terms UTF-8 字节上限，失败退出码为 `1`）。
4. **流程可演进**：若家人要求改变长描结构（例如取消三段式），走 `99-meta-evolve` 的 `workflow_override` 同步更新 Skill、校验器参数与业务考题，绝不让旧格式在单品档案里残留。
