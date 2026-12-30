# Amazon Ops Harness（亚马逊精铺运营 · 极简自进化工作区 v0.2）

跨平台（Mac / Windows）、跨 Agent（**Antigravity / Codex 原生通用**）的极简亚马逊精铺运营 Harness。

## 核心特性（v0.2）

- **对家人完全无感**：日常只需把领星/卖家精灵导出表或新品资料放进 `inbox/`，像带助理一样自然提需求、自然吐槽“哪里不好、应该怎么改、为什么”。
- **立即 RSI 热生效 + 防污染隔离**：日常吐槽经 `tools/rsi_recorder.py` 自动编译进 `knowledge/candidates/ACTIVE.md`，**下一轮/下个新会话起手必读、立刻生效**；回复“仅本次”可一键 `demote` 撤回，且不直接污染正式 `knowledge/rules/`。
- **原生技能目录**：全部 11 个 Skill 遵循开放标准放在 `.agents/skills/`，Codex 与 Antigravity 均可原生懒加载与识别 `$grill-me`。
- **原生直读领星表**：`excel_guard.py`、`html_validator.py`、`sp_term_planner.py`、`restock_calc.py` 均原生支持 `.xlsx/.csv` 与确定性校验。
- **一键双向同步**：Windows 家人双击 `sync.cmd`、Mac 架构师运行 `./sync.sh` 即可自动拉取最新规则并回传本周纠偏记录。

## 快速开始

### 1. 家人日常使用（Windows Codex）
1. 首次拉取与安装依赖：
   ```powershell
   git clone https://github.com/yclog/amazon-ops-harness.git
   cd amazon-ops-harness
   pip install openpyxl
   ```
2. 用 Codex 打开本目录（自动加载 `AGENTS.md` 与 `.agents/skills/`）。
3. 把原始导出表或新品素材放进 `inbox/`，自然对话即可；每周结束双击 **`sync.cmd`** 同步本周积累的经验。

### 2. 架构师周末维护（Mac Antigravity，约 10 分钟）
1. 运行 `./sync.sh` 拉取家人本周纠偏数据。
2. 对 Antigravity 说一句：**“跑一次周末 RSI 复盘”**（触发 `97-rsi-review`），审核 `ACTIVE.md` 里的候选规则并转正/剪枝。
3. 运行 `./sync.sh` 推回给家人端。
