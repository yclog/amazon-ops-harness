# EVOLUTION.md — 自演进版本志

## v1.0.0（2026-12-31 · 初始种子架构，经 Carbon + GPT-6.3-Astra 双轮独立红队收敛）
- **核心架构反转**：受保护内核（`KERNEL.md`、`AGENTS.md`、`kernel/`、`evals/safety/`）守住可信边界；外层业务流程（`ROUTER.md`、`.agents/skills/`、`tools/`、`contracts/`、`views/`、`evals/workflows/`）支持强模型在隔离候选区内自主演进与推翻重塑。
- **修复全部 v0.2 红队漏洞**：
  1. `kernel/artifact_guard.py` + `tools/excel_guard.py`：规范化单元格坐标防 `$U$3` / `U03` 绕过锁，全表核验公式零误改，补齐 `snapshot`。
  2. `tools/restock_calc.py`：禁缺列静默补 0，检测重复库存表头与未缓存公式，按 `(store, site, asin)` 严格行顺序不变聚合，修正中文 `"否"` 布尔解析，分离 `eligible_qty` 与 `review_required_qty`。
  3. `tools/sp_term_planner.py`：欧陆逗号小数解析（防 `€1,23` 变 `123`），混币种拦截，严格优先客户搜索词，缺订单保持 `null`，关联 `memory_store` 过滤不兼容词并仅允许 `eligible_terms` 进建组草案。
  4. `tools/html_validator.py`：校验空正文与空章节，失败返回进程退出码 `1`。
  5. `tools/weekly_labeler.py`：新增确定性 B1–B4 分级工具（原始精度、空白原标签隔离、特殊标签保留）。
  6. `kernel/memory_store.py`：基于只追加事件 + 可重建 SQLite，强制拒绝重复键 JSON、禁单品缺 ID 泄漏全局、未获人确认的策略禁入生效态。
  7. `kernel/release_gate.py` + `kernel/eval_runner.py`：候选隔离施工（`skills-src/` 避开 `.agents/` 只读沙箱）、TOCTOU 防篡改、并发陈旧候选拦截、政策版本兼容回滚保护、逐对象历史回放。
- **扩大 `Grill` 引擎**：解开死板问数限制，覆盖零预设新流程、推翻旧流程、标杆考题审题、规则冲突溯源与历史 G01–G25 清零五大场景。

## v1.0.1（2026-12-31 · 独立代码实现评审后的加固）
- 同步脚本：自进化发版后，经完整性校验再一并提交可演化文件，并用 `--autostash` 拉取，避免脏工作区卡住 rebase。
- 记忆：`confirmed_by_event_id` 现已真正写入磁盘事件；`record-fact` 命令行不再接受 `system_seed`，`trusted_user` 必须附家人原话 `--user-quote` 作为审计证据。
- 发版：发版清单迁至 `evolution/release_manifest.json`（`kernel/` 发版零写入）；候选区删除的顶层文件会同步从生产删除；`test_s07` 在门禁内仍执行 R01/R02/R03，仅跳过嵌套递归部分。
- 广告词：领星同时含“订单/广告订单”“销售额/广告销售额”时优先取广告归因列；`€1,234` 按千分位解析；广告组草案币种字段改为 `currency` + `daily_budget` / `default_bid`。
- 备货：JSON 重复 `(store, site, asin)` 直接拒收；待调仓大于可用库存标 G24 待核。
- 已知未处理：嵌套 Schema 递归校验、无商品 ID 查询时单品临时项过滤（P2，留待下版）。

## v1.1.0（2026-12-31 · 整合 v1.0.2 止血修复 + 生产证据与实战复盘底座，经 Carbon + GPT-6.3-Astra 第三轮红队收敛）
- **v1.0.2 证据可信性止血**：
  - `kernel/memory_store.py`：统一写入与重放校验门禁（P0-01）；规范化 `content_hash` 幂等去重与冲突隔离表 `event_conflicts`（P0-02）；顺序无关 `supersedes_id` 对账（`pending_confirmation` 绝不抹掉已确认旧策略，P0-03）；严格实体/站点（`UK ≠ EU`）/阶段/历史时点 `recorded_at <= as_of` 作用域过滤（P0-04）；原子临时库重建防损坏事件覆写可用库（C25）。
  - `kernel/auth_ledger.py`：新增否定词与引号引用拦截（“不要以后都这样”等不再误判为授权，P0-05/C17）。
  - `kernel/artifact_guard.py`：保持 `diff_workbooks()` 纯只读，并在 `verify_excel_modification()` 拦截整张工作表增删（P0-07）。
  - `kernel/release_gate.py`：白名单隔离候选舞台（绝不拷入生产 `memory/`，P0-06/C29）；增加不可复用 `build_id`、发布单写入锁 `.promote.lock` 与“从已验证舞台直接安装”（P0-13）。
  - `kernel/eval_runner.py` & `kernel/schema_validator.py` & `contracts/`：递归对象/数组 Schema 校验并补齐 `campaigns` / `items` 元素契约；强制执行必测回放与必测能力清单防静默删除（P1-12/C30）。
  - `tools/restock_calc.py`（P0-08）：同组任意行缺周销强制隔离，任意库存分项冲突与行顺序无关。
  - `tools/weekly_labeler.py`（P1-09）：修正欧陆逗号小数（`10,0%` -> `0.10`）。
  - `tools/sp_term_planner.py`（P1-10）：传入 `--site` 隔离记忆，合并未知订单标 `orders_partially_unknown`，生成 `decision_batch_id` 与逐活动 `action_id`，提示超过 14 天的陈旧快照。
  - `sync.cmd` / `sync.sh`（P0-11）：移除不存在的 `pending_signals.jsonl`，改为存在路径严格单独暂存失败即报；`memory/views/` 移出 Git 跟踪。
- **v1.1 生产证据与实战复盘底座（三区物理隔离 + 固定接收内核 + 可演化外层采集）**：
  - `kernel/tool_runtime.py`：分离 `task_id`/`run_id`/`build_id`，登记正式运行、中断未完成态、交付快照、报错及正常退出业务告警，并内置 PII 脱敏。
  - `collectors/`（可演化外层，仅具 `L0_observed` 观察权限）：`dirty_sample.py`（最小可复现脱敏切片）、`excel_changes.py`（只读三层语义 Diff 与另存为匹配，零修改仅记 `observed_unchanged`）、`codex_hooks.py`（官方 Hooks 仅存本机）、`codex_sessions.py`（授权路径边界、半行延迟游标、剔除粘贴报告、格式漂移降级不卡业务）。
  - `tools/capture_sync.py`、`tools/review_digest.py`（5 页 15 分钟复盘简报 + 可选脱敏 `review-export/` 包）、`tools/context_pack.py`（快速只读 + 严格上下文预算）、`tools/sync_background.cmd` & `tools/install_autosync_win.cmd`。
  - 新增端到端验收测试集 `evals/safety/test_evidence_pipeline.py`（覆盖 `C01–C32` 核心自动化场景）。
