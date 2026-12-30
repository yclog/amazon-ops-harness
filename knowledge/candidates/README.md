# 候选规则区（Staging / Candidates · 立即热生效）

此处存放由 `99-silent-rsi` 在日常使用中静默捕获的 L2 候选规则，统一由 `tools/rsi_recorder.py` 管理：

- **`ACTIVE.md`（热生效索引）**：每次 `record` / `demote` / `promote` 后自动编译生成。`AGENTS.md` 和全部 5 条业务 Skill 起手必读 `ACTIVE.md`，因此家人刚吐槽完的规则**下一秒/下个会话立刻生效**。
- **`C001_xxx.json`（结构化候选项）**：保留完整原话、改法、原因和正反例；若家人回复“仅本次”，由 `tools/rsi_recorder.py demote --id C001` 一键撤回并移入单品 `facts.md`。
- **周末转正**：架构师运行 `97-rsi-review` 审核冲突与回归后，通过 `tools/rsi_recorder.py promote --id C001` 正式合入 `knowledge/rules/`。
