@echo off
REM Mollibrary WebUI - Windows one-click launcher
REM First run auto-detects Python 3.10-3.12, creates .venv and installs deps.
REM All smart logic lives in bootstrap.py; this file only finds a Python to run it.
REM NOTE: keep this file ASCII-only (cmd reads .bat as GBK on Chinese systems,
REM so Chinese text here would be mojibake). Chinese messages live in bootstrap.py.
REM Interactive first run offers PDF/OCR and multiple text or vision models.
REM Pass --setup to reopen the wizard. Downloads are verified and cached.
setlocal
title Mollibrary WebUI
cd /d "%~dp0.."
set "PYTHONIOENCODING=utf-8"

REM Optional: discover the project-local portable EPUBCheck runtime
REM (webui\.llm-cache\epubcheck-runtime). Discovery only - never downloads
REM or installs anything; missing files leave the environment untouched.
set "EPUBCHECK_RT=%CD%\webui\.llm-cache\epubcheck-runtime"
if exist "%EPUBCHECK_RT%\java\bin\java.exe" (
    where java >nul 2>nul
    if errorlevel 1 (
        set "PATH=%EPUBCHECK_RT%\java\bin;%PATH%"
        if not defined JAVA_HOME set "JAVA_HOME=%EPUBCHECK_RT%\java"
    )
)
if not defined BBM_EPUBCHECK_JAR if exist "%EPUBCHECK_RT%\epubcheck-5.4.0\epubcheck.jar" set "BBM_EPUBCHECK_JAR=%EPUBCHECK_RT%\epubcheck-5.4.0\epubcheck.jar"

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
