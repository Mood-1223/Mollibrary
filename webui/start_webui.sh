#!/usr/bin/env bash
# Mollibrary WebUI —— macOS/Linux 一键启动
# 首次运行会自动探测 Python 3.10-3.12、创建 .venv、安装依赖。
# 版本把关、venv 管理、依赖安装等逻辑都在根目录 bootstrap.py 中，
# 本脚本只负责找到"任意一个 Python"去运行它。
#
# 交互式首次启动可选 PDF/OCR 组件及多个普通或视觉模型。
# 使用 --setup 重新打开完整向导。已下载文件会校验并复用。
set -euo pipefail
cd "$(dirname "$0")/.."

# 可选：发现项目本地便携 EPUBCheck 运行时（约定目录
# webui/.llm-cache/epubcheck-runtime）。只做发现，不下载、不安装；
# 文件缺失或系统已有 java 时环境保持原样。
_EPUBCHECK_RT="$PWD/webui/.llm-cache/epubcheck-runtime"
if ! command -v java >/dev/null 2>&1 && [ -x "$_EPUBCHECK_RT/java/bin/java" ]; then
  export PATH="$_EPUBCHECK_RT/java/bin:$PATH"
  if [ -z "${JAVA_HOME:-}" ]; then
    export JAVA_HOME="$_EPUBCHECK_RT/java"
  fi
fi
if [ -z "${BBM_EPUBCHECK_JAR:-}" ] && [ -f "$_EPUBCHECK_RT/epubcheck-5.4.0/epubcheck.jar" ]; then
  export BBM_EPUBCHECK_JAR="$_EPUBCHECK_RT/epubcheck-5.4.0/epubcheck.jar"
fi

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
