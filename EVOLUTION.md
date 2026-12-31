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
