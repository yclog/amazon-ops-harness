#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/4] 检查并提交本地记忆事件与已验收的新版本..."
git add memory/events/ memory/open_questions.md memory/pending_signals.jsonl 2>/dev/null || true
# 自进化发版后的可演化文件仅在完整性校验通过（合法封版）时一并提交，避免脏工作区卡住 rebase
if python3 kernel/release_gate.py check-integrity >/dev/null 2>&1; then
  git add ROUTER.md EVOLUTION.md .agents/skills tools contracts views evals/workflows evals/fixtures evolution/releases evolution/release_manifest.json 2>/dev/null || true
fi
if ! git diff --cached --quiet; then
  git commit -m "memory sync: $(date +%Y-%m-%d)"
fi

echo "[2/4] 安全拉取远端更新..."
if ! git pull --rebase --autostash origin main; then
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
