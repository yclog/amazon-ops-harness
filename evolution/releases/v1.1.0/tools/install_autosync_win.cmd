@echo off
chcp 65001 >nul
set SCRIPT_DIR=%~dp0
set BG_CMD=%SCRIPT_DIR%sync_background.cmd

echo 正在注册每日 18:30 无打扰自动同步计划任务（AmazonOpsHarnessSync）...
schtasks /Create /F /SC DAILY /TN "AmazonOpsHarnessSync" /TR "\"%BG_CMD%\"" /ST 18:30
if errorlevel 1 (
    echo [提示] 注册失败，请尝试右键“以管理员身份运行”，或改为下班双击 sync.cmd。
    pause
    exit /b 1
)
echo 已注册成功！以后每天 18:30 将在后台静默同步（含单实例锁与日志 memory\runtime\sync.log）。
pause
