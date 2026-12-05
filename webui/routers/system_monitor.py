"""Small, bounded system-monitor endpoints for the new WebUI."""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import time
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from fastapi import APIRouter

router = APIRouter()
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BOOKS_DIR = Path(os.environ.get("BBM_WEBUI_BOOKS_DIR", PROJECT_ROOT / "test_books"))
_STARTED_AT = time.monotonic()
_GPU_CACHE_LOCK = Lock()
_GPU_CACHE_AT = 0.0
_GPU_CACHE: dict[str, Any] = {"available": False, "reason": "尚未探测", "devices": []}
_GPU_ENUM_LOCK = Lock()
_GPU_ENUM_STARTED = False
_GPU_NAMES: list[dict[str, str]] | None = None


def _scan_gpu_names() -> None:
    global _GPU_NAMES
    try:
        from webui.local_llm.devices import enumerate_gpus
        names = [{"name": str(row.get("name") or ""), "via": str(row.get("via") or "")}
                 for row in enumerate_gpus() if row.get("name")]
    except Exception:
        names = []
    with _GPU_ENUM_LOCK:
        _GPU_NAMES = names


def _start_gpu_scan() -> None:
    global _GPU_ENUM_STARTED
    with _GPU_ENUM_LOCK:
        if _GPU_ENUM_STARTED:
            return
        _GPU_ENUM_STARTED = True
    Thread(target=_scan_gpu_names, name="system-monitor-gpu-scan", daemon=True).start()


def _gpu_fallback(reason: str) -> dict[str, Any]:
    names = _GPU_NAMES
    devices = [{
        "name": row["name"], "utilization_percent": None,
        "memory_used_bytes": None, "memory_total_bytes": None, "temperature_c": None,
    } for row in names or []]
    if names is None:
        return {"available": False, "reason": "GPU 正在探测", "devices": []}
    return {"available": bool(devices), "reason": reason if devices else reason, "devices": devices}


def _gpu_metrics() -> dict[str, Any]:
    """Read NVIDIA telemetry when the vendor CLI is present; never block long."""
    global _GPU_CACHE_AT, _GPU_CACHE
    _start_gpu_scan()
    now = time.monotonic()
    with _GPU_CACHE_LOCK:
        if now - _GPU_CACHE_AT < 5:
            return dict(_GPU_CACHE)
        exe = shutil.which("nvidia-smi")
        if not exe:
            result = _gpu_fallback("GPU 名称可用；当前驱动不提供 nvidia-smi 指标")
        else:
            try:
                proc = subprocess.run(
                    [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, errors="replace", timeout=1.5, check=False,
                )
                if proc.returncode != 0:
                    detail = (proc.stderr or "nvidia-smi 返回错误").strip()[:160]
                    result = _gpu_fallback(detail)
                else:
                    devices = []
                    for row in csv.reader(proc.stdout.splitlines()):
                        if len(row) < 5:
                            continue
                        name, util, used, total, temp = (part.strip() for part in row[:5])

                        def number(value: str) -> float | None:
                            try:
                                return float(value) if value and value.upper() not in {"N/A", "[N/A]"} else None
                            except ValueError:
                                return None

                        devices.append({
                            "name": name,
                            "utilization_percent": number(util),
                            "memory_used_bytes": (number(used) * 1024 * 1024) if number(used) is not None else None,
                            "memory_total_bytes": (number(total) * 1024 * 1024) if number(total) is not None else None,
                            "temperature_c": number(temp),
                        })
                    result = {"available": bool(devices),
                              "reason": "" if devices else "nvidia-smi 未返回设备",
                              "devices": devices}
            except (OSError, subprocess.TimeoutExpired) as exc:
                result = _gpu_fallback(str(exc)[:160])
        _GPU_CACHE_AT = now
        _GPU_CACHE = result
        return dict(result)


def _collect_metrics() -> dict[str, Any]:
    sampled_at = time.time()
    result: dict[str, Any] = {
        "sampled_at": sampled_at,
        "server_uptime_seconds": max(0, time.monotonic() - _STARTED_AT),
        "cpu_percent": None,
        "memory": None,
        "disk": None,
        "gpu": _gpu_metrics(),
        "metrics_error": "",
    }
    try:
        import psutil
    except ImportError:
        result["metrics_error"] = "未安装 psutil，CPU、内存和磁盘指标不可用"
        return result

    try:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(BOOKS_DIR))
        result.update({
            "cpu_percent": psutil.cpu_percent(interval=0.1),
            "memory": {
                "used_bytes": int(memory.used),
                "total_bytes": int(memory.total),
                "available_bytes": int(memory.available),
                "percent": float(memory.percent),
            },
            "disk": {
                "path": str(BOOKS_DIR),
                "used_bytes": int(disk.used),
                "total_bytes": int(disk.total),
                "free_bytes": int(disk.free),
                "percent": float(disk.percent),
            },
        })
    except Exception as exc:  # noqa: BLE001 - unsupported host metrics stay unavailable
        result["metrics_error"] = f"系统指标读取失败：{type(exc).__name__}"
    return result


@router.get("/api/system/metrics")
def system_metrics() -> dict[str, Any]:
    # FastAPI runs sync routes in its bounded worker pool so CPU sampling and
    # the optional driver probe never block the async task/SSE event loop.
    return _collect_metrics()


@router.get("/api/local-model/logs")
def local_model_logs(limit: int = 200) -> dict[str, Any]:
    limit = max(1, min(int(limit), 1000))

    def read_tail() -> dict[str, Any]:
        try:
            from webui.local_llm.runtime import log_path, log_tail
            path = log_path(PROJECT_ROOT)
            exists = path.is_file()
            return {"file": str(path), "exists": exists,
                    "lines": log_tail(PROJECT_ROOT, n=limit).splitlines() if exists else []}
        except Exception as exc:  # noqa: BLE001 - surface absence without breaking monitor
            return {"exists": False, "lines": [], "error": type(exc).__name__}

    return read_tail()
