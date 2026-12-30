---
name: 98-business-grill
description: 亚马逊业务三级提问梯度协议：平时无感不打扰，遇高风险口径缺口或连改两次不对味时自动启动 grilling 决策树并落盘规则。
---

# 业务级提问梯度协议（98-business-grill）

核心原则：**不该问时闭嘴干活，该问透时一次问清，同一个业务口径一辈子只问家人一次。**

## 三级触发条件

### L0 · 静默执行（默认）
- 规则在 `knowledge/rules/` 明确、单品事实在 `products/<ASIN>/facts.md` 齐全、风险低。
- **动作**：0 提问，直接出结果。

### L1 · 轻量快问（1 轮选择题）
- 触发：新品缺 3–5 个关键参数（电压、配件数、兼容机型），或广告扩词有 2–5 个词相关性拿不准。
- **动作**：借用 `grilling` 的编号 + 推荐答案格式，**仅发 1 轮**；让家人回复“1是，2改xxx”即可继续。答复直接写入 `products/<ASIN>/facts.md`。

### L2 · 深度追问（启动 `.agents/skills/grilling/SKILL.md`）
- 仅在以下 3 种情况触发：
  1. 当前任务撞上 `knowledge/open_questions.md`（G01–G25）中未决的高风险业务口径（例如待调仓算不算可用库存、广告共投优先级、新品合规红线）；
  2. 家人对同一类产出**连续 2 次表示不满意/改偏**（说明隐性标准尚未对齐）；
  3. 用户主动调用 `$grill-me` 或明确要求“把这块规则彻底理清”。
- **动作**：
  1. 先查清本地所有可查事实（表格、单品档案、历史记录），绝不问废话；
  2. 按 `grilling` 协议用大白话、带推荐答案逐轮问透决策树；
  3. **问完立刻闭环落盘**：
     - 调用 `tools/rsi_recorder.py record --scope candidate ...` 记录拍板结果并自动刷新 `knowledge/candidates/ACTIVE.md`（**立即生效**）；
     - 若用户明确授权直接写入正式规则，同步调用 `tools/rsi_recorder.py promote --id <ID>`；
     - 将 `knowledge/open_questions.md` 中对应的 `Gxx` 标记为 `[x] 已确认` 并注明生效日期。
