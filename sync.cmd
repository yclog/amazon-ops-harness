@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/4] 正在备份并提交本地新增经验记录...
git add memory/events/ memory/open_questions.md memory/pending_signals.jsonl 2>nul
rem 自进化发版后的可演化文件仅在完整性校验通过（合法封版）时一并提交，避免脏工作区卡住 rebase
python kernel/release_gate.py check-integrity >nul 2>nul
if not errorlevel 1 (
    git add ROUTER.md EVOLUTION.md .agents/skills tools contracts views evals/workflows evals/fixtures evolution/releases evolution/release_manifest.json 2>nul
)
git diff --cached --quiet
if errorlevel 1 (
    for /f "tokens=1-3 delims=/ " %%a in ("%date%") do set TODAY=%%a-%%b-%%c
    git commit -m "memory sync: %TODAY%"
    if errorlevel 1 (
        echo [警告] 本地提交失败，已保留原文件，请联系维护者检查。
        pause
        exit /b 1
    )
)

echo [2/4] 正在安全拉取云端更新...
git pull --rebase --autostash origin main
if errorlevel 1 (
    echo [提示] 检测到同步冲突，正在自动回退到安全备份状态，不会丢失你的本地记录...
    git rebase --abort 2>nul
    for /f "tokens=1-3 delims=/ " %%a in ("%date%") do set BDATE=%%a%%b%%c
    git branch "backup-local-%BDATE%-%RANDOM%"
    echo [提示] 你的本地记录已安全备份，请截图联系维护者协助合并。
    pause
    exit /b 1
)

echo [3/4] 正在同步到云端...
git push origin main
if errorlevel 1 (
    echo [提示] 网络推送暂未成功，记录已安全保存在本机，稍后联网再双击一次即可。
    pause
    exit /b 1
)

echo [4/4] 正在重建本地知识视图...
python kernel/memory_store.py rebuild
if errorlevel 1 (
    echo [提示] 视图重建失败，请确认已安装 Python。
    pause
    exit /b 1
)

echo 全部同步完成！按任意键关闭窗口。
pause >nul
