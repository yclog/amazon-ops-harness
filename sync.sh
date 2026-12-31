#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/5] 非阻塞运行本地采集（只读 Excel 语义 Diff）..."
python3 tools/capture_sync.py >/dev/null 2>&1 || echo "[提示] 采集存在告警（不影响同步），详见本地 capture_health。"

echo "[2/5] 严格暂存已脱敏共享事件与合法封版文件..."
# P0-11: 不再引用已废除的 pending_signals.jsonl；每个存在路径单独 git add 且失败即报错！
if [ -d "memory/events" ]; then
  git add -- memory/events
fi
if [ -f "memory/open_questions.md" ]; then
  git add -- memory/open_questions.md
fi
if python3 kernel/release_gate.py check-integrity >/dev/null 2>&1; then
  for p in ROUTER.md EVOLUTION.md .agents/skills collectors tools contracts views evals/workflows evals/fixtures evolution/releases evolution/release_manifest.json; do
    if [ -e "$p" ]; then
      git add -- "$p"
    fi
  done
fi

if ! git diff --cached --quiet; then
  git commit -m "sync: $(date +%Y-%m-%d)"
fi

echo "[3/5] 安全拉取远端更新..."
if ! git pull --rebase --autostash origin main; then
  git rebase --abort 2>/dev/null || true
  BACKUP="backup-local-$(date +%Y%m%d-%H%M%S)"
  git branch "$BACKUP"
  echo "[冲突保护] 已中止 rebase 并创建本地备份分支 $BACKUP，本地记录无损。"
  exit 1
fi

echo "[4/5] 推送到远端..."
git push origin main

echo "[5/5] 原子重建本地 SQLite、可读视图与复盘简报..."
python3 kernel/memory_store.py rebuild
python3 tools/review_digest.py >/dev/null 2>&1 || true
echo "同步完成！"
