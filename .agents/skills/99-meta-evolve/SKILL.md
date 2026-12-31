---
name: 99-meta-evolve
description: 自演进元引擎与零预设新流程孵化器：管理快慢双回路、6要素依据门禁、四阶段新流程生长与候选区隔离发版。
---

# 自演进元引擎与新流程孵化器（99-meta-evolve）

本技能指导强模型在保证可信边界（`KERNEL.md`）的前提下，安全、有依据地自主改造外层 Harness 并孵化无预设新业务。

## 一、快慢双回路

### 快回路（日常赶活）
1. 优先秒级交付当下任务；
2. 捕获 `AI 初稿 vs 家人最终改法/原话` 的客观偏差，经 `kernel/memory_store.py` 记入 `memory/events/` 或 `memory/pending_signals.jsonl`；
3. 若发现家人默默手改了 Excel，用 `tools/excel_guard.py diff` 自动抽取差异供后续确认；
4. 涉及单品客观规格直接更新 `product_fact`；仅本次临时例外强制绑定 `valid_until`。

### 慢回路（发起外层 Harness 改写）
发起任何 Skill、`collectors/`、`tools/`、`contracts/`、`ROUTER.md`、`views/` 修改前，必须凑齐 **6 要素依据**：
1. 客观 Draft vs Final 偏差样本；
2. 持续性定性（`wisdom` / `tactic` / `ephemeral`）；
3. 触发条件与反例边界；
4. 系统病灶归类（缺知识只写 `memory/`；流程顺序错改 Skill；解析/算账/视图错改 `tools/`）；
5. 证据可信等级（用户偏好 / 客观事实 / 后台回执 / 后续商业结果）；
6. **失效/可证伪条件**。

## 二、安全改写与原子发版 5 步（严禁原地改根目录）

1. **初始化候选隔离区**：
   `python kernel/release_gate.py init-candidate --id <run_id>`
   （Skill 源文件被映射到 `evolution/candidates/<run_id>/skills-src/`，规避 Codex `.agents/` 只读沙箱。）
2. **先立考题（Red-before-Green）**：在候选区的 `evals/workflows/` 新增复现当前病灶的测试（必要时经 `98-business-grill` 与家人审题确认反例陷阱），确认旧版确实失败。
3. **自由施工**：在 `evolution/candidates/<run_id>/` 内改写或新造 Skill、`collectors/`、Python 脚本、声明式视图或 `contracts/` 版本化 Schema（已发布契约只许新增 `v2`，严禁原地改写旧语义）。
4. **门禁发版**：
   `python kernel/release_gate.py promote --candidate <run_id>`
   自动校验：受保护内核零篡改 + 并发版本与 `build_id` 未陈旧 + 白名单隔离舞台（不拷入生产 `memory/`）跑通 Safety（含 C01–C32 证据管道）/ Workflow / 必测逐对象回放 / 路由防冲突全绿 + 无 TOCTOU 事后篡改 → 从已验证舞台安装并刷新 `evolution/release_manifest.json`。
5. **复盘燃料来源**：定期跑 `python tools/review_digest.py` 阅读 `memory/views/REVIEW_INBOX.md`（先看采集覆盖健康度，再挑 Top 3–5 独立任务复现问题进入本流程）。
6. **记录进化志**：简明说明“改了什么、依据是什么、怎么验证通过”，并提醒更新 `EVOLUTION.md`。

*若改写导致问题，执行 `python kernel/release_gate.py rollback` 自动退回上一兼容实现并清除故障版本生成的派生快照（不会丢掉任何已确认事实，且若回滚会恢复已废止业务流程则自动拦下）。*

## 三、零预设新流程四阶段孵化（对家人只呈现 3 步）

当需求未命中 `ROUTER.md` 时：
1. **Explore（探索态 · 先干活）**：调用 `98-business-grill` 按决策树问透新业务核算口径与异常边界，用临时逻辑交付结果；未定口径处标明待核，绝不直接写入正式商品成本。
2. **Candidate（候选态 · 家人说“以后复用”后启动）**：在隔离候选区创建：
   - 新契约 `contracts/<ns>/<entity>.v1.schema.json`
   - 新 Skill `skills-src/0X-<name>/SKILL.md`
   - 可复用脚本 `tools/<name>.py`
   - 经家人确认的首批能力考题（含正常、输入变换、缺失、异常、反例）
3. **Trial（试用态）**：高风险新流程（涉及资金、成本分摊、采购、考核）在仅有 1 份真实样本时先进入 `lifecycle_state: trial` 限定匹配试用；不得直接抢占已有 `active` 路由。
4. **Active（正式态）**：积累 ≥ 2 份独立真实样本验证并通过路由防冲突测试后，升级为 `active` 并注册正式路由。

## 四、推翻/合并现有预设流程（`workflow_override`）
1. 必须使用 `98-business-grill` 明确确认“破什么、立什么、保什么”，通过 `kernel/auth_ledger.py` 记录可信授权；
2. 先运行 `scan_override_impact` 检查 Skill、校验器、路由及单品记忆里是否残留旧流程文字，防止“借尸还魂”；
3. 按 `capabilities` 维度只归档被废止的业务能力考题（**绝不物理删除**），继续保留空白标签保护、精度校验等未废止能力。
