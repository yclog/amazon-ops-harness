# Amazon Ops Harness（v1.0 自演进 Meta-Harness）

跨平台（Mac / Windows）、跨 Agent（**Codex / Antigravity 原生通用**）的亚马逊欧洲站精铺运营自演进系统。经过 Gemini Carbon 与 Codex `gpt-6.3-astra (high)` 两轮独立红队架构审查收敛。

## 核心架构（不变内核 + 可塑外壳）

- **受保护内核**（`KERNEL.md`、`AGENTS.md`、`kernel/`、`evals/safety/`）：守住 7 条安全公理（`S01–S07`）、契约化记忆存储、Excel 独立核验、可信授权与候选门禁。
- **可塑业务外壳**（`ROUTER.md`、`.agents/skills/`、`tools/`、`contracts/`、`views/`、`evals/workflows/`）：强模型可在 **`evolution/candidates/<run_id>/`** 隔离区内自由重写、新增或推翻重塑任何业务流程（包括最初预设的 5 条线），经四道门禁全绿后原子发版。
- **扩大版 Grill 引擎**（`.agents/skills/98-business-grill/SKILL.md`）：跑熟活零打扰；在新增无预设流程、推翻旧流程、共创标杆考题、规则冲突溯源、清理 G01–G25 五大场景按决策树逐轮问透。

## 常用命令

```bash
# 拉取当前作用域上下文 + 检查内核完整性
python tools/context_pack.py --namespace sp_ads --product-id uk_B0H6J67Z82

# 运行全部四道门禁（安全公理 + 业务能力 + 逐对象历史回放 + 路由防冲突）
python kernel/eval_runner.py --all

# 自演进标准流程（严禁原地改根目录）
python kernel/release_gate.py init-candidate --id <run_id>
# ...在 evolution/candidates/<run_id>/ 内施工（Skill 在 skills-src/）...
python kernel/release_gate.py promote --candidate <run_id>

# 检查 / 恢复未走门禁的本地脏改
python kernel/release_gate.py check-integrity --heal

# 回滚（自动清理故障版本派生快照，保留全部人工确认事实）
python kernel/release_gate.py rollback
```

## 家人端同步
- Windows：双击 **`sync.cmd`**（自动先提交本地事件再安全拉取、遇冲突自动建备份分支、末尾重建本地视图，绝不让家人面对 Git 报错）。
- Mac：运行 **`./sync.sh`**。
