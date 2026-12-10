@echo off
setlocal
chcp 65001 >nul
title YouTube Downloader - CLI
cd /d "%~dp0"

if "%~1"=="" goto usage

python "%~dp0main.py" %*
set RC=%errorlevel%
echo.
pause
exit /b %RC%

:usage
echo Usage: download.bat "YouTube URL" [more URLs...]
echo.
echo Examples:
echo   download.bat "https://www.youtube.com/watch?v=xxxx"
echo   download.bat "https://youtu.be/xxxx" --h264
echo   download.bat "https://youtu.be/xxxx" -p 2160
echo   download.bat "https://youtu.be/xxxx" --info
echo   download.bat "https://youtu.be/xxxx" -o D:\Videos
echo.
pause
exit /b 1
