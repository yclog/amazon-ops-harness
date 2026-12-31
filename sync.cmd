@echo off
setlocal
cd /d "%~dp0" || exit /b 1
python -X utf8 ops.py sync
set "result=%errorlevel%"
if not "%result%"=="0" echo Sync failed. Local records retained.
if not "%1"=="background" pause
exit /b %result%
