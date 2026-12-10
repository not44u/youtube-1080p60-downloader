@echo off
setlocal
chcp 65001 >nul
title YouTube Downloader - Node Check
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found in PATH.
  echo Install Python 3.10+ and make sure "python" works in cmd.
  pause
  exit /b 1
)

python "%~dp0check_node.py"
set RC=%errorlevel%
echo.
if not "%RC%"=="0" echo [exit code %RC%]
echo ------------------------------------------------
echo Done. Press any key to close this window.
pause >nul
exit /b %RC%
