@echo off
rem Double-click to give the newest test version to everyone (see release.py).
rem Another one:  promote.bat 20270104.1
title Promote VPN Tool
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
rem one block, so it's read completely before anything replaces this file
(
    %PY% release.py --promote %*
    echo.
    pause
    exit /b
)
