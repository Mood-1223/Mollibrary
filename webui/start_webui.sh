#!/usr/bin/env bash
# 译书坊 WebUI —— macOS/Linux 一键启动
cd "$(dirname "$0")/.." || exit 1
exec python3 webui/server.py
