#!/usr/bin/env bash
# Mollibrary WebUI —— macOS/Linux 一键启动
# 首次运行会自动探测 Python 3.10-3.12、创建 .venv、安装依赖。
# 版本把关、venv 管理、依赖安装等逻辑都在根目录 bootstrap.py 中，
# 本脚本只负责找到"任意一个 Python"去运行它。
set -euo pipefail
cd "$(dirname "$0")/.."

BOOT_PY=""
for c in python3.12 python3.11 python3.10 python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    BOOT_PY="$c"
    break
  fi
done

if [ -z "$BOOT_PY" ]; then
  echo "错误：未找到 Python。请先安装 3.10-3.12：" >&2
  echo "  macOS:          brew install python@3.12" >&2
  echo "  Debian/Ubuntu:  sudo apt install python3.12 python3.12-venv" >&2
  echo "  Fedora/RHEL:    sudo dnf install python3.12" >&2
  exit 1
fi

exec "$BOOT_PY" bootstrap.py "$@"
