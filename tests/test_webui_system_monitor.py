from __future__ import annotations

import asyncio
import pathlib
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace

from webui import server
from webui.routers import system_monitor as monitor


def test_collect_metrics_returns_host_values_and_gpu_fallback(monkeypatch):
    memory = SimpleNamespace(used=40, total=100, available=60, percent=40.0)
    disk = SimpleNamespace(used=25, total=100, free=75, percent=25.0)
    fake_psutil = SimpleNamespace(
        virtual_memory=lambda: memory,
        disk_usage=lambda _path: disk,
        cpu_percent=lambda interval: 12.5 if interval == 0.1 else 0.0,
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    monkeypatch.setattr(monitor, "BOOKS_DIR", Path("/library"))
    monkeypatch.setattr(monitor, "_gpu_metrics", lambda: {"available": False, "reason": "none", "devices": []})

    result = monitor._collect_metrics()

    assert result["cpu_percent"] == 12.5
    assert result["memory"] == {
        "used_bytes": 40, "total_bytes": 100, "available_bytes": 60, "percent": 40.0,
    }
    assert result["disk"] == {
        "path": "/library", "used_bytes": 25, "total_bytes": 100,
        "free_bytes": 75, "percent": 25.0,
    }
    assert result["metrics_error"] == ""


def test_collect_metrics_reports_psutil_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(monitor, "_gpu_metrics", lambda: {"available": False, "reason": "none", "devices": []})

    result = monitor._collect_metrics()

    assert result["cpu_percent"] is None
    assert result["memory"] is None
    assert result["disk"] is None
    assert "psutil" in result["metrics_error"]


def test_gpu_driver_probe_is_cached_between_refreshes(monkeypatch):
    calls = []
    monkeypatch.setattr(monitor, "_start_gpu_scan", lambda: None)
    monkeypatch.setattr(monitor.shutil, "which", lambda name: calls.append(name) or None)
    monkeypatch.setattr(monitor, "_GPU_NAMES", [])
    monkeypatch.setattr(monitor, "_GPU_CACHE_AT", 0.0)
    monkeypatch.setattr(monitor, "_GPU_CACHE", {"available": False, "reason": "stale", "devices": []})

    first = monitor._gpu_metrics()
    second = monitor._gpu_metrics()

    assert first["reason"] == "GPU 名称可用；当前驱动不提供 nvidia-smi 指标"
    assert second == first
    assert calls == ["nvidia-smi"]


# ---------------------------------------------------------------------------
# /api/server/logs 与 /api/task/logs：有界尾读 + limit 夹取（Phase 5.1 修复）
# ---------------------------------------------------------------------------


def test_server_logs_reads_only_bounded_tail(tmp_path, monkeypatch):
    log = tmp_path / "server.log"
    lines = [f"line-{i:04d} " + "x" * 64 for i in range(2000)]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(server, "LOG_FILE", log)

    def _forbidden_read_text(*_args, **_kwargs):
        raise AssertionError("server_logs 必须有界尾读，不允许整文件 read_text()")

    monkeypatch.setattr(pathlib.Path, "read_text", _forbidden_read_text)

    result = asyncio.run(server.server_logs(limit=50))

    assert result["exists"] is True
    assert result["file"] == str(log)
    assert result["lines"] == lines[-50:]


def test_server_logs_clamps_limit_and_drops_partial_boundary_line(tmp_path, monkeypatch):
    log = tmp_path / "server.log"
    # 第一行长度恰好等于尾读窗口：窗口起点切在该行中间，半截行必须被丢弃
    boundary = "y" * server.SERVER_LOG_TAIL_MAX_BYTES
    log.write_text("\n".join([boundary, "tail-1", "tail-2"]) + "\n", encoding="utf-8")
    monkeypatch.setattr(server, "LOG_FILE", log)

    clamped_low = asyncio.run(server.server_logs(limit=0))
    assert clamped_low["lines"] == ["tail-2"]

    clamped_high = asyncio.run(server.server_logs(limit=10 ** 9))
    assert clamped_high["lines"] == ["tail-1", "tail-2"]


def test_server_logs_missing_file_reports_absent(tmp_path, monkeypatch):
    absent = tmp_path / "absent.log"
    monkeypatch.setattr(server, "LOG_FILE", absent)

    result = asyncio.run(server.server_logs())

    assert result == {"file": str(absent), "exists": False, "lines": []}


def test_task_logs_clamps_limit_to_positive_bounded_range(monkeypatch):
    monkeypatch.setattr(server, "TASK", SimpleNamespace(logs=deque(f"line-{i}" for i in range(5))))

    assert asyncio.run(server.task_logs()) == {"lines": [f"line-{i}" for i in range(5)]}
    assert asyncio.run(server.task_logs(limit=2)) == {"lines": ["line-3", "line-4"]}
    # 0 / 负数会被夹到 1：旧实现 [-0:] 会返回全部、负数会从头部切片
    assert asyncio.run(server.task_logs(limit=0)) == {"lines": ["line-4"]}
    assert asyncio.run(server.task_logs(limit=-3)) == {"lines": ["line-4"]}
    assert asyncio.run(server.task_logs(limit=10 ** 9)) == {"lines": [f"line-{i}" for i in range(5)]}
