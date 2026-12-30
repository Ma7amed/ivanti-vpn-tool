@echo off
rem Double-click to publish the newest ivanti-vpn-tool*.zip from Downloads (see release.py).
rem You can also drop a zip onto this file.
title Publish VPN Tool
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
rem one block, so it's read completely before release.py replaces this file
(
    %PY% release.py %*
    echo.
    pause
    exit /b
)
