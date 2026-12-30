# 候选规则区（Staging / Candidates）

此处存放由 `99-silent-rsi` 在日常使用中静默捕获的 L2 候选规则。

- **平时**：状态为 `active_candidate` 的条目可被 Agent 软参考，但不直接修改 `knowledge/rules/` 主规则。
- **周末**：架构师运行 `97-rsi-review` 审核冲突、跑回归检验并决定转正进 `knowledge/rules/` 或归档删除。
