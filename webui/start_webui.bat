@echo off
REM Mollibrary WebUI - Windows one-click launcher
REM First run auto-detects Python 3.10-3.12, creates .venv and installs deps.
REM All smart logic lives in bootstrap.py; this file only finds a Python to run it.
REM NOTE: keep this file ASCII-only (cmd reads .bat as GBK on Chinese systems,
REM so Chinese text here would be mojibake). Chinese messages live in bootstrap.py.
setlocal
title Mollibrary WebUI
cd /d "%~dp0.."
set "PYTHONIOENCODING=utf-8"

set "BOOT="

REM Prefer the py launcher (only present with a real Python install)
where py >nul 2>nul && set "BOOT=py -3"

REM Fall back to python, skipping the Microsoft Store alias (WindowsApps)
if not defined BOOT (
    for /f "delims=" %%i in ('where python 2^>nul') do (
        if not defined BOOT (
            echo %%i | findstr /i "WindowsApps" >nul || set "BOOT=python"
        )
    )
)

if not defined BOOT (
    echo [ERROR] Python not found. Please install Python 3.10-3.12:
    echo   winget install Python.Python.3.12
    echo   or download from python.org and CHECK "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
)

%BOOT% bootstrap.py %*
if errorlevel 1 (
    echo.
    echo Startup failed. See the message above.
    pause
    exit /b 1
)
endlocal
