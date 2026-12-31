#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/4] 检查并提交本地记忆事件..."
git add memory/events/ memory/open_questions.md memory/pending_signals.jsonl 2>/dev/null || true
if ! git diff --cached --quiet; then
  git commit -m "memory sync: $(date +%Y-%m-%d)"
fi

echo "[2/4] 安全拉取远端更新..."
if ! git pull --rebase origin main; then
  git rebase --abort 2>/dev/null || true
  BACKUP="backup-local-$(date +%Y%m%d-%H%M%S)"
  git branch "$BACKUP"
  echo "[冲突保护] 已中止 rebase 并创建本地备份分支 $BACKUP，本地记录无损。"
  exit 1
fi

echo "[3/4] 检查并推送到远端..."
git push origin main

echo "[4/4] 重建本地 SQLite 与可读视图..."
python3 kernel/memory_store.py rebuild
echo "同步完成！"
