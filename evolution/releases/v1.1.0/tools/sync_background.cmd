@echo off
chcp 65001 >nul
cd /d "%~dp0\.."

set LOCKFILE=memory\runtime\sync.lock
set LOGFILE=memory\runtime\sync.log
if not exist "memory\runtime" mkdir "memory\runtime"

if exist "%LOCKFILE%" (
    echo [%date% %time%] SKIP: previous sync still running >> "%LOGFILE%"
    exit /b 0
)
echo %RANDOM% > "%LOCKFILE%"

echo [%date% %time%] START background sync >> "%LOGFILE%"
python tools/capture_sync.py >> "%LOGFILE%" 2>&1

if exist "memory\events" git add -- memory/events >> "%LOGFILE%" 2>&1
if exist "memory\open_questions.md" git add -- memory/open_questions.md >> "%LOGFILE%" 2>&1
python kernel/release_gate.py check-integrity >nul 2>nul
if not errorlevel 1 (
    for %%p in (ROUTER.md EVOLUTION.md .agents/skills collectors tools contracts views evals/workflows evals/fixtures evolution/releases evolution/release_manifest.json) do (
        if exist "%%p" git add -- "%%p" >> "%LOGFILE%" 2>&1
    )
)
git diff --cached --quiet
if errorlevel 1 (
    for /f "tokens=1-3 delims=/ " %%a in ("%date%") do set TODAY=%%a-%%b-%%c
    git commit -m "auto-sync: %TODAY%" >> "%LOGFILE%" 2>&1
)

git pull --rebase --autostash origin main >> "%LOGFILE%" 2>&1
if errorlevel 1 (
    git rebase --abort >> "%LOGFILE%" 2>&1
    echo [%date% %time%] ERROR: rebase conflict aborted >> "%LOGFILE%"
    del /q "%LOCKFILE%" 2>nul
    exit /b 1
)

git push origin main >> "%LOGFILE%" 2>&1
python kernel/memory_store.py rebuild >> "%LOGFILE%" 2>&1
python tools/review_digest.py >> "%LOGFILE%" 2>&1
echo [%date% %time%] DONE >> "%LOGFILE%"

del /q "%LOCKFILE%" 2>nul
exit /b 0
