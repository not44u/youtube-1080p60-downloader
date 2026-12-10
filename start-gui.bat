@echo off
setlocal
chcp 65001 >nul
title YouTube 1080p60+ Downloader
cd /d "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 goto useconsole

start "" pythonw "%~dp0gui.py"
exit /b 0

:useconsole
python "%~dp0gui.py"
if errorlevel 1 pause
exit /b 0
