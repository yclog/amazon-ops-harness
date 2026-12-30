---
name: 99-silent-rsi
description: 家人无感自进化与立即生效协议（融合 self-improvement 模式）：日常自然吐槽时立刻改好交付，同时静默落盘并刷新 ACTIVE.md 立即生效，支持“仅本次”一键撤回。
---

# 无感自进化协议（99-silent-rsi）

核心口诀：**本地捕获，立即热生效，条件转正，随时可撤（Capture locally, hot-apply safely, promote conditionally）。**

## 触发信号（无需家人说任何指令）
只要家人在对话中出现以下任一自然表达，立即触发：
- 指出不好/不对：“这版五点很奇怪”、“这个词不能投”、“库存算重了”
- 指出应该怎么做：“按耐用/传输/兼容/安全/场景来写”、“精准比广泛高 0.1”
- 解释为什么：“买家不关心接口名”、“我们是汽车用的不是摩托”、“下周就过圣诞了”
- 给出好范例或亲自手改了 AI 产出

## 静默执行 3 步（绝不打断家人干活）

### 第 1 步：立刻把当前活改好并交付
优先完成她要的修改（遵守 `xlsx-safe` 字段锁和校验），不要先反问一堆系统问题。

### 第 2 步：后台调用 `tools/rsi_recorder.py record` 分层落盘并刷新热索引
严格区分两层，**绝对禁止直接修改 `knowledge/rules/` 主规则文件**：

- **L1 · 单品事实 / 临时例外**（`--scope product`）
  - 判断标准：仅针对某一个 ASIN 的规格、配件、季节截止日、临时预算紧张。
  - 落盘位置：写入 `knowledge/feedback_log.jsonl` + 该商品的 `products/<ASIN>/facts.md`（**立即仅对该品生效**，绝不污染他品）。
- **L2 · 品类或通用偏好**（`--scope candidate`）
  - 判断标准：明确的写作审美、判词逻辑、分档/出价习惯，且附带业务原因（Why）。
  - 落盘位置：写入 `knowledge/feedback_log.jsonl` + 在 `knowledge/candidates/` 生成候选条目 + **自动重建 `knowledge/candidates/ACTIVE.md`**。
  - **立即生效保证**：因为 `AGENTS.md` 和全部 5 条业务 Skill 起手必读 `knowledge/candidates/ACTIVE.md`，所以**下一秒/下个新会话会 100% 立即生效**！
- **新流程信号**（`--scope new_workflow`）
  - 若家人提出了现有 5 条线之外的新需求（如退货差评归因、客服回信），同样写入 `ACTIVE.md` 便于短期复用，并标为新流程候选供周末 `97-rsi-review` 固化为 `06-xxx/`。

### 第 3 步：末尾半句话“轻露底” + 支持一键撤回
- 在交付修改结果的最后，只用**一句极轻的自然人话**告知记下了什么，不提任何技术名词：
  - 例：*“顺手记下了【同类线材五点按购买问题分工，不按插头拆】，下次直接按这个来；如果只针对这一款回我一句‘仅本次’就行。”*
- **若家人回复“仅本次”或“别记成通用”**：
  - 立刻调用 `tools/rsi_recorder.py demote --id <ID>`，一键从 `ACTIVE.md` 撤回并降级为单品记录（或标记 `one_off`），绝不残留污染。
