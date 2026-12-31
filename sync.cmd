@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/5] 正在安全检查已交付表格的修改痕迹（只读，不改动原表）...
python tools/capture_sync.py >nul 2>nul
if errorlevel 1 (
    echo [提示] 采集有小异常（不影响同步与使用），已记入本地健康日志。
)

echo [2/5] 正在备份并提交本地经验事件与已验收新版本...
if exist "memory\events" (
    git add -- memory/events
    if errorlevel 1 (
        echo [警告] 暂存 memory/events 失败，已停止同步以免漏传！请联系维护者检查。
        pause
        exit /b 1
    )
)
if exist "memory\open_questions.md" (
    git add -- memory/open_questions.md
    if errorlevel 1 (
        echo [警告] 暂存 open_questions.md 失败，已停止同步以免漏传！
        pause
        exit /b 1
    )
)
python kernel/release_gate.py check-integrity >nul 2>nul
if not errorlevel 1 (
    for %%p in (ROUTER.md EVOLUTION.md .agents/skills collectors tools contracts views evals/workflows evals/fixtures evolution/releases evolution/release_manifest.json) do (
        if exist "%%p" git add -- "%%p"
    )
)
git diff --cached --quiet
if errorlevel 1 (
    for /f "tokens=1-3 delims=/ " %%a in ("%date%") do set TODAY=%%a-%%b-%%c
    git commit -m "sync: %TODAY%"
    if errorlevel 1 (
        echo [警告] 本地提交失败，已保留原文件，请联系维护者检查。
        pause
        exit /b 1
    )
)

echo [3/5] 正在安全拉取云端更新...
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

echo [4/5] 正在同步到云端...
git push origin main
if errorlevel 1 (
    echo [提示] 网络推送暂未成功，记录已安全保存在本机，稍后联网再双击一次即可。
    pause
    exit /b 1
)

echo [5/5] 正在重建本地知识视图与复盘简报...
python kernel/memory_store.py rebuild
if errorlevel 1 (
    echo [提示] 视图重建失败（若提示事件损坏，已自动保留上一份可用数据库），请联系维护者。
    pause
    exit /b 1
)
python tools/review_digest.py >nul 2>nul

echo 全部同步完成！按任意键关闭窗口。
pause >nul
