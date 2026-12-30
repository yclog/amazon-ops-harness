@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] 正在拉取最新业务规则...
git pull --rebase origin main
if errorlevel 1 (
    echo [提示] 拉取失败，请检查网络或联系维护者处理冲突。
    pause
    exit /b 1
)

echo [2/3] 正在检查本地是否有新的单品档案或纠偏记录...
git add knowledge/ products/
git diff --cached --quiet
if errorlevel 1 (
    for /f "tokens=1-3 delims=/ " %%a in ("%date%") do set TODAY=%%a-%%b-%%c
    git commit -m "ops sync: %TODAY%"
    echo [3/3] 正在同步到云端...
    git push origin main
) else (
    echo [3/3] 本地没有新记录需要上传，已是最新状态。
)

echo 完成！按任意键关闭窗口。
pause >nul
