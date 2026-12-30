---
name: 97-rsi-review
description: 架构师周末 10 分钟 RSI 复盘与技能固化协议（融合 skill-creator 思路）：审阅候选规则、查冲突、跑回归验证、规则剪枝与新流程打包。
---

# 周末 RSI 复盘与规则进化（97-rsi-review）

面向系统维护者（架构师）每周花 10 分钟运行，保持 Harness 越用越准且不膨胀。

## 复盘 5 步流

1. **汇总本周增量**
   - 运行 `tools/rsi_recorder.py list-active` 查看 `knowledge/candidates/ACTIVE.md` 与所有待转正候选条目。
   - 按业务线分组展示：哪些是重复出现 ≥ 2 次的高频痛点，哪些只是偶发个案。

2. **冲突与边界审查**
   - 对照 `knowledge/rules/` 现有规则，检查每条候选是否与旧规则打架。
   - 若有冲突，必须明确**适用范围条件**（站点、类目、生命周期），严禁无条件覆盖旧规则。

3. **回归验证（防技能污染）**
   - 用 `knowledge/examples/` 里的历史正反例检查新规则：确认新规则能解决本次报错，且不会把以前家人满意的旧案例改坏。
   - 若修改了 `tools/` 下的确定性脚本，必须跑对应单元测试/真实样本校验。

4. **正式转正与规则剪枝（Rule Pruning）**
   - 经维护者拍板的候选条目，运行 `tools/rsi_recorder.py promote --id <ID>` 归档候选并刷新 `ACTIVE.md`，将精炼规则合入 `knowledge/rules/<line>_rules.md`，配对正反例合入 `knowledge/examples/`。
   - **剪枝铁律**：每份 `knowledge/rules/*.md` 严控 **≤ 40 条精炼规则**。合并重复表达，主动删除已被强模型原生做好或已被上位原则覆盖的旧补丁。

5. **新流程一键固化（借鉴 `skill-creator`）**
   - 若 `feedback_log.jsonl` 中存在跑顺了的新需求（`scope=new_workflow`），按标准一键生成：
     1. `.agents/skills/0X-<name>/SKILL.md`（含清晰触发描述、必读 `ACTIVE.md` 与规则、核心步骤与风控护栏）；
     2. `knowledge/rules/<name>_rules.md`；
     3. 在 `AGENTS.md` 路由表追加 1 行；
     4. 如含高频机械计算，补齐对应 `tools/` Python 脚本。
   - 完成后运行 `sync.sh`（或 `git commit && git push`）同步给家人端。
