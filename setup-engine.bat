@echo off
setlocal
chcp 65001 >nul
title YouTube Downloader - Fetch yt-dlp Engine
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found in PATH.
  pause
  exit /b 1
)

python "%~dp0tools\fetch_engine.py" %*
set RC=%errorlevel%
echo.
echo ------------------------------------------------
echo Done. Press any key to close this window.
pause >nul
exit /b %RC%
