"""真实集成回归：浏览器挂着 /api/task/stream SSE 时 Ctrl-C 必须能退出服务。

隔离实测发现的缺陷：task_stream() 在无事件时每 15s 无限发 keepalive，
uvicorn 默认 graceful shutdown 会无限等待长驻 SSE 连接关闭——SIGINT 后
server 进程永不退出（当时只能 SIGKILL）。修复：uvicorn.run 配置
timeout_graceful_shutdown 上限，到点取消请求任务后仍执行 lifespan
shutdown（TASK.stop 的子进程 SIGINT→检查点流程不变）。

纪律：
* 子进程 = 真实 ``python webui/server.py``，但全部 BBM_WEBUI_* 状态路径
  重定向进 tmp_path——真实 server 启动会做 stale-run 清扫并写 server.log，
  绝不允许触碰仓库真实 config.json / runs / schedule / logs；
* 只对子进程发 SIGINT（等价 Ctrl-C）；等待退出带硬性 deadline，超时
  SIGKILL 兜底并判失败（本仓库无 pytest-timeout，测试必须自保）。
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "webui" / "server.py"

READY_TIMEOUT = 90.0   # server.py 导入 fastapi/book_maker 全链路，冷启动较慢
EXIT_TIMEOUT = 25.0    # 修复后：SSE 5s 超时取消 + lifespan 清扫应远小于此


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _isolated_env(tmp_path: Path, port: int) -> dict[str, str]:
    state = tmp_path / "state"
    (state / "books").mkdir(parents=True)
    (state / "runs").mkdir()
    (state / "logs").mkdir()
    (state / "config.json").write_text("{}", encoding="utf-8")
    env = dict(os.environ)
    env.update({
        "BBM_WEBUI_HOST": "127.0.0.1",
        "BBM_WEBUI_PORT": str(port),
        "BBM_WEBUI_BOOKS_DIR": str(state / "books"),
        "BBM_WEBUI_RUNS_DIR": str(state / "runs"),
        "BBM_WEBUI_CONFIG_PATH": str(state / "config.json"),
        "BBM_WEBUI_SCHEDULE_PATH": str(state / "schedule.json"),
        "BBM_WEBUI_LOG_DIR": str(state / "logs"),
    })
    return env


def _wait_ready(port: int, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + READY_TIMEOUT
    last_err = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"server 提前退出（exit={proc.returncode}）")
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("GET", "/api/info")
            body = conn.getresponse().read()
            conn.close()
            if json.loads(body).get("version"):
                return
        except OSError as exc:
            last_err = str(exc)
        time.sleep(0.4)
    raise AssertionError(f"server 未在 {READY_TIMEOUT}s 内就绪：{last_err}")


def _hold_sse(port: int) -> http.client.HTTPConnection:
    """建立 SSE 连接并读到 hello 事件后保持不关——复现浏览器挂流场景。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", "/api/task/stream")
    resp = conn.getresponse()
    assert resp.status == 200
    deadline = time.monotonic() + 10.0
    seen = b""
    while time.monotonic() < deadline and b"event: hello" not in seen:
        chunk = resp.read1(4096)  # SSE 是流：read1 有数据即返回，read 会等满长度
        if not chunk:
            break
        seen += chunk
    assert b"event: hello" in seen, f"SSE 未收到 hello：{seen[:200]!r}"
    return conn


def test_sigint_exits_while_task_stream_sse_held(tmp_path):
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(SERVER)], cwd=str(ROOT),
        env=_isolated_env(tmp_path, port),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    sse = None
    try:
        _wait_ready(port, proc)
        sse = _hold_sse(port)  # 无任务事件的长驻 SSE，正是阻塞退出的连接
        t0 = time.monotonic()
        proc.send_signal(signal.SIGINT)  # 等价终端 Ctrl-C
        try:
            proc.wait(timeout=EXIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise AssertionError(
                f"挂 SSE 时 SIGINT 后 {EXIT_TIMEOUT}s 内未退出（修复失效）")
        assert proc.returncode == 0, proc.returncode
    finally:
        if sse is not None:
            sse.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
