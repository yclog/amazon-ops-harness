# Amazon Ops Harness（v1.1 生产证据与自演进 Meta-Harness）

跨平台（Mac / Windows）、跨 Agent（**Codex / Antigravity 原生通用**）的亚马逊欧洲站精铺运营自演进系统。经过 Gemini 与 Codex `gpt-6.3-astra (high)` 三轮独立红队架构审查收敛。

## 核心架构（不变内核 + 可演化采集与业务外壳）

- **受保护内核**（`KERNEL.md`、`AGENTS.md`、`kernel/`、`evals/safety/`）：守住安全公理（`S01–S07`）与证据原则（`D01–D06`）、统一事件校验与幂等重放、运行/交付登记（`tool_runtime.py`）、Excel 锁与整表防护、白名单隔离候选发版与唯一 `build_id`。
- **可演化采集层**（`collectors/`）：只具备 `L0_observed` 观察权限，故障绝不阻塞正常业务：
  - `collectors/dirty_sample.py`：允许字段 + 脱敏最小可复现切片（报错行 + 同键关联行 + 1 条正常对照行）；
  - `collectors/excel_changes.py`：纯只读三层语义 Excel Diff（行列重排零误报、另存为匹配、零修改只标 `observed_unchanged`）；
  - `collectors/codex_hooks.py`：官方 Codex Hooks 接收端（仅写入本机 gitignored `memory/runtime/observations.db`）；
  - `collectors/codex_sessions.py`：受限授权本地会话增量补漏（Windows 路径边界、半行延迟、剔除粘贴报告）。
- **可演化业务外壳**（`ROUTER.md`、`.agents/skills/`、`tools/`、`contracts/`、`views/`、`evals/workflows/`）。
- **三区物理隔离**：
  - `memory/runtime/`（全量 gitignore）：原始对话、Excel 快照、原始脏切片、游标、健康日志、`memory.db` / `observations.db`；
  - `memory/events/`（进 Git）：经允许字段与脱敏后的原子只追加共享事件；
  - `memory/views/`（全量 gitignore）：本地重建可读视图与 `REVIEW_INBOX.md`。

## 常用命令

```bash
# 拉取当前作用域干净上下文（快速只读，不扫磁盘大表）
python tools/context_pack.py --namespace sp_ads --product-id uk_B0H6J67Z82 --site UK

# 非阻塞运行本地采集（只读 Excel 语义 Diff；加 --include-sessions 启用授权会话补漏）
python tools/capture_sync.py

# 生成 5 页 15 分钟实战复盘简报（及可选脱敏复盘包）
python tools/review_digest.py
python tools/review_digest.py --export-dir review-export

# 运行全部四道门禁（安全公理 + 证据管道 C01–C32 + 必测业务能力 + 必测回放 + 路由防冲突）
python kernel/eval_runner.py --all

# 打印 Codex 官方 Hooks 配置片段
python collectors/codex_hooks.py --print-config

# 自演进标准流程（严禁原地改根目录）
python kernel/release_gate.py init-candidate --id <run_id>
python kernel/release_gate.py promote --candidate <run_id>
```

## 家人端同步
- Windows 手动：双击 **`sync.cmd`**（非阻塞只读抓差 → 严格暂存现有路径不漏提交 → 拉取/推送 → 原子重建本地视图与复盘简报）。
- Windows 每日下班自动同步（可选）：运行一次 **`tools/install_autosync_win.cmd`**（调用无 `pause`、带单实例锁与日志的 `tools/sync_background.cmd`）。
- Mac：运行 **`./sync.sh`**。
