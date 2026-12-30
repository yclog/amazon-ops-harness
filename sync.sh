#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/3] 拉取最新业务规则与纠偏记录..."
git pull --rebase origin main

echo "[2/3] 检查本地变更..."
git add AGENTS.md README.md .agents/ tools/ knowledge/ products/ sync.cmd sync.sh pyproject.toml
if ! git diff --cached --quiet; then
  git commit -m "harness sync: $(date +%Y-%m-%d)"
  echo "[3/3] 推送到 GitHub..."
  git push origin main
else
  echo "[3/3] 无待推送变更，已是最新。"
fi
