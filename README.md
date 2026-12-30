# Amazon Ops Harness（亚马逊精铺运营 · 极简自进化工作区）

跨平台（Mac / Windows）、跨 Agent（**Antigravity / Codex 原生通用**）的极简亚马逊精铺运营 Harness。

## 设计理念

- **对家人完全无感**：日常只需把领星/卖家精灵导出表或新品资料放进 `inbox/`，像带助理一样自然提需求、自然吐槽“哪里不好、应该怎么改、为什么”。
- **统一单品档案**：`products/<ASIN>/` 打通选品、Listing、周打标、SP 广告、备货 5 条业务线，避免信息孤岛。
- **确定性脚本干脏活**：`tools/` 里的纯 Python 脚本负责字段锁、Excel Diff、HTML/字节校验、搜索词去重拆组和库存算账，零 AI 幻觉。
- **无感 HOTL + 防污染 RSI**：日常纠偏先按单品（L1）与通用偏好候选（L2）分层记录，每周末花 10 分钟审核剪枝转正进 `knowledge/rules/`。

## 快速开始

### 1. 家人日常使用（Windows Codex 或 Antigravity）
1. 用 Codex / Antigravity 打开本目录（自动加载 `AGENTS.md`）。
2. 把原始导出表或新品素材放进 `inbox/`，直接用自然语言提需求，例如：
   - “帮我写一下 inbox 里这款新品的 UK Listing”
   - “帮我筛一下这批 OBD2 搜索词，按习惯出建广告方案”
   - “帮我跑一下本周打标 / 备货缺口”
3. 不满意时直接吐槽：“五点别按插头拆，按卖点写，买家更关心能不能直接用”。系统会立刻改好并悄悄记住。

### 2. 架构师周末维护（Mac Antigravity，约 10 分钟）
1. 拉取同步后的仓库，说一句：“跑一次周末 RSI 复盘”（触发 `97-rsi-review`）。
2. 审阅 `knowledge/candidates/` 里的候选规则，确认转正或剪枝，推送回仓库即可。

### 3. 运行环境（仅需 Python 3.10+）
```bash
# 推荐用 uv（自动隔离环境，零污染）
uv run python tools/html_validator.py --help
uv run python tools/excel_guard.py --help
uv run python tools/sp_term_planner.py --help
uv run python tools/restock_calc.py --help
uv run python tools/rsi_recorder.py --help
```
