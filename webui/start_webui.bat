@echo off
REM 译书坊 WebUI —— Windows 一键启动
cd /d "%~dp0.."
python webui\server.py
pause
