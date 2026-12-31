@echo off
cd /d "%~dp0.." || exit /b 1
if not exist memory\runtime mkdir memory\runtime
call sync.cmd background >>memory\runtime\sync.log 2>&1
exit /b %errorlevel%
