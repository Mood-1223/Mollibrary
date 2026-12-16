# -*- coding: utf-8 -*-
"""阶段4：llama-server 生命周期与后台翻译电源管理 离线回归测试。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不起整个 webui app —— 直接调用路由函数 / runtime / loader；
* 真实 HTTP 只打本机回环 stub 服务器；代理是测试内自建的本地模拟代理，
  记录每一条经代理的请求（用于断言「健康检查绝不走代理」）；
* 进程所有权测试只对**本测试自己派生、且用完即杀**的短寿命子进程操作，
  绝不触碰用户进程；绝不使用 killall / 按端口 / 按进程名盲杀。

覆盖：
1. 健康检查在「端口已监听但未就绪」时等待而非误判就绪（503 / body status!=ok）；
2. 健康检查不走代理（模拟 Clash 代理环境 + 记录代理流量的本地模拟代理）；
3. 有界重试 + 进程早退快速失败（不盲等 180s）；
4. 进程所有权：PID 复用（同 PID 不同启动时间/命令行）→ 拒绝停止；
   外部共享服务器（owned=False）→ 绝不触碰；取消翻译任务不停共享服务器；
5. 电源管理：Windows API 调用层断言（获取/释放、绝无 ES_DISPLAY_REQUIRED），
   Linux logind/systemd-inhibit 逻辑 mock，macOS caffeinate -is -w <pid> 断言；
6. 服务器异常退出 → 检查点已保存 → 恢复后可续译（第 21/27 段事实固化）；
   TXT/SRT 拒绝把空译文写进检查点；
7. 服务错误与翻译错误区分（SERVICE_UNAVAILABLE:: 归因）；
8. 大日志有界读取、verbosity 默认值与过滤流式日志：验收证据行落盘 /
   prompt・sampler 等请求噪声零落盘 / stdout 管道不反压卡死 / 落盘硬顶 /
   无证据时 verify_offload 绝不误报成功。
"""

from __future__ import annotations

import asyncio
import ctypes
import http.server
import io
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from ebooklib import epub, ITEM_DOCUMENT
from fastapi import HTTPException

from book_maker import keep_awake as ka
from book_maker.errors import SERVICE_UNAVAILABLE_MARK, ServiceUnavailableError
from book_maker.loader.epub_loader import EPUBBookLoader
from book_maker.loader.srt_loader import SRTBookLoader
from book_maker.loader.txt_loader import TXTBookLoader
from webui import server
from webui.local_llm import runtime, store

# ---------------------------------------------------------------------------
# 环境/夹具
# ---------------------------------------------------------------------------

_NET_ENV_KEYS = (
    "http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
    "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY",
    "BBM_TAILSCALE_BYPASS", "BBM_TAILSCALE_HOSTS", "BBM_TAILSCALE_DOMAINS",
    "BBM_TAILSCALE_CIDRS", "BBM_TAILSCALE_CLI_PROBE", "BBM_LLM_CACHE",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    """代理/Tailscale/llm 缓存环境隔离；pid.json 落 tmp_path。"""
    for key in _NET_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    fake_cache = str(tmp_path / ".llm-cache")
    import webui.local_llm.store as _store
    monkeypatch.setattr(_store, "cache_dir", lambda root: Path(fake_cache))
    monkeypatch.setattr(runtime, "cache_dir", lambda root: Path(fake_cache))
    try:
        from book_maker import network_policy
        network_policy.clear_tailscale_cli_cache()
    except Exception:
        pass
    yield
    try:
        from book_maker import network_policy
        network_policy.clear_tailscale_cli_cache()
    except Exception:
        pass


class _MockProxyServer:
    """本地模拟 HTTP 代理：记录每一条经代理发出的请求（用于断言直连）。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _handle(self, method: str) -> None:
                with owner._lock:
                    owner.requests.append({"method": method, "path": self.path})
                body = json.dumps({"via": "mock_proxy"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host, self.port = self._httpd.server_address
        self.url = f"http://{self.host}:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _StubLLMServer:
    """可编程的 llama-server 行为替身：/health 与 /v1/models 可逐阶段切换。

    phases: 列表，每项为 ("loading" | "ready")；/health 依次消耗，
    耗尽后停留最后一项。ready 时 /v1/models 返回 hymt2-local。
    """

    def __init__(self, phases=("ready",)) -> None:
        self.phases = list(phases)
        self.health_requests = 0
        self._lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                path = self.path.split("?")[0]
                if path.endswith("/health"):
                    with owner._lock:
                        idx = min(owner.health_requests, len(owner.phases) - 1)
                        phase = owner.phases[idx]
                        owner.health_requests += 1
                    if phase == "ready":
                        body = json.dumps({"status": "ok"}).encode()
                        self._send(200, body)
                    else:
                        body = json.dumps({"error": {"message": "Loading model"}}).encode()
                        self._send(503, body)
                elif path.endswith("/models"):
                    with owner._lock:
                        idx = min(owner.health_requests, len(owner.phases) - 1)
                        phase = owner.phases[idx]
                    if phase == "ready":
                        body = json.dumps({"data": [{"id": "hymt2-local"}]}).encode()
                        self._send(200, body)
                    else:
                        body = json.dumps({"data": []}).encode()
                        self._send(200, body)
                else:
                    self._send(404, b"{}")

            def _send(self, code, body):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.api_base = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def mock_proxy():
    p = _MockProxyServer()
    yield p
    p.close()


@pytest.fixture
def free_dead_port():
    """一个当前无监听的回环端口（连接立即被拒绝）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _DeadProc:
    """进程早退替身：poll() 立即返回非零。"""

    returncode = 1

    def poll(self):
        return 1


# ---------------------------------------------------------------------------
# 1. 健康检查：端口已监听但未就绪 → 等待而非误判就绪
# ---------------------------------------------------------------------------


def test_probe_health_503_loading_is_not_ready():
    srv = _StubLLMServer(phases=("loading",))
    try:
        res = runtime.probe_health(srv.api_base, timeout=3)
        assert res["ok"] is False
        assert res["status"] == "loading"
        assert res["http_status"] == 503
        assert runtime.health_ok(srv.api_base, timeout=3) is False
    finally:
        srv.close()


def test_probe_health_body_status_not_ok_is_not_ready():
    """HTTP 200 但 body status != ok（如 {"status":"loading"}）→ 判定未就绪。"""
    srv = _StubLLMServer(phases=("ready",))
    # 直接把 /health 响应改成 200 + 非 ok body
    owner = srv

    class Tainted(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            body = json.dumps({"status": "loading model"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    port = srv.port
    srv.close()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Tainted)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        res = runtime.probe_health(f"http://127.0.0.1:{port}/v1", timeout=3)
        assert res["ok"] is False
        assert res["http_status"] == 200  # 端口确实在监听、返回了 200
        assert "未就绪" in res["detail"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_wait_health_keeps_waiting_while_loading_then_times_out():
    """端口监听、返回 503：wait_health 绝不误判就绪，会轮询多次直至超时。"""
    srv = _StubLLMServer(phases=("loading",))
    try:
        t0 = time.monotonic()
        with pytest.raises(runtime.ServerError) as exc_info:
            runtime.wait_health(srv.api_base, timeout_s=1.2,
                                poll_interval=0.2, max_interval=0.4)
        elapsed = time.monotonic() - t0
        assert "超时" in str(exc_info.value)
        assert srv.health_requests >= 2  # 期间持续轮询而非立即放弃
        assert 0.9 <= elapsed < 8  # 遵守总时长上限，也不提前返回
    finally:
        srv.close()


def test_verify_server_ready_requires_health_then_models():
    """就绪流程：/health 200 → /v1/models 含目标模型 → 通过。"""
    srv = _StubLLMServer(phases=("loading", "loading", "ready"))
    try:
        res = runtime.verify_server_ready(
            srv.api_base, expected_model="hymt2-local",
            max_attempts=6, base_delay=0.05, max_delay=0.1, total_timeout=10)
        assert res["ok"] is True
        assert res["models"] == ["hymt2-local"]
        assert srv.health_requests >= 3  # 前 2 次 503 被等待而非误判
    finally:
        srv.close()


def test_verify_server_ready_rejects_wrong_model_alias():
    srv = _StubLLMServer(phases=("ready",))
    try:
        with pytest.raises(runtime.ServerError) as exc_info:
            runtime.verify_server_ready(
                srv.api_base, expected_model="other-model",
                max_attempts=1, base_delay=0.05, total_timeout=5)
        assert "/v1/models" in str(exc_info.value) or "other-model" in str(exc_info.value)
    finally:
        srv.close()


def test_dead_process_detected_fast_no_blind_wait(free_dead_port):
    """进程早退：立即失败并附日志末尾，绝不空等整个超时时长。"""
    t0 = time.monotonic()
    with pytest.raises(runtime.ServerError) as exc_info:
        runtime.wait_health(
            f"http://127.0.0.1:{free_dead_port}/v1", timeout_s=120,
            proc=_DeadProc(), poll_interval=0.2, max_interval=0.5)
    elapsed = time.monotonic() - t0
    assert elapsed < 5  # 远小于 120s
    assert "提前退出" in str(exc_info.value)


def test_verify_server_ready_bounded_total_duration(free_dead_port):
    """服务始终未就绪：有界重试 + 总时长上限（绝不无限等待）。"""
    t0 = time.monotonic()
    with pytest.raises(runtime.ServerError):
        runtime.verify_server_ready(
            f"http://127.0.0.1:{free_dead_port}/v1",
            max_attempts=3, base_delay=0.1, max_delay=0.2,
            total_timeout=2.0, probe_timeout=0.5)
    assert time.monotonic() - t0 < 10


# ---------------------------------------------------------------------------
# 2. 健康检查不走代理（模拟代理环境断言直连）
# ---------------------------------------------------------------------------


def test_health_and_models_never_go_through_proxy(mock_proxy):
    """Clash 全量代理变量下：/health、/v1/models、alias_matches 全部真实直连，
    代理服务器零请求。"""
    srv = _StubLLMServer(phases=("ready",))
    os.environ["HTTP_PROXY"] = mock_proxy.url
    os.environ["HTTPS_PROXY"] = mock_proxy.url
    os.environ["http_proxy"] = mock_proxy.url
    os.environ["https_proxy"] = mock_proxy.url
    try:
        assert runtime.probe_health(srv.api_base, timeout=3)["ok"] is True
        assert runtime.health_ok(srv.api_base, timeout=3) is True
        ok, ids, err = runtime.fetch_models(srv.api_base, timeout=3)
        assert ok and ids == ["hymt2-local"] and not err
        assert runtime.alias_matches(srv.api_base) is True
        assert runtime.models_ready(srv.api_base, "hymt2-local")[0] is True
        # 代理上没有任何本机回环流量
        assert mock_proxy.requests == []
        assert srv.health_requests >= 1
    finally:
        srv.close()


def test_verify_server_ready_under_proxy_env_direct(mock_proxy):
    """健康门禁全程（含重试/退避）直连，代理零流量。"""
    srv = _StubLLMServer(phases=("loading", "ready"))
    os.environ["ALL_PROXY"] = mock_proxy.url  # 最高优先级代理变量
    try:
        res = runtime.verify_server_ready(
            srv.api_base, expected_model="hymt2-local",
            max_attempts=5, base_delay=0.05, max_delay=0.1, total_timeout=10)
        assert res["ok"] is True
        assert mock_proxy.requests == []
    finally:
        srv.close()


# ---------------------------------------------------------------------------
# 3. 进程所有权：PID 复用 / 外部共享 / 取消任务不停共享服务器
# ---------------------------------------------------------------------------


class _Sleeper:
    """本测试派生的短寿命子进程（命令行可注入伪造的 server_path/--port 片段）。"""

    def __init__(self, marker: str, port: int) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-c",
             "import time,sys; time.sleep(60)",
             f"--port={port}", "--alias=hymt2-local", marker],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # 等待进程真正起来
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if runtime._pid_alive(self.proc.pid):
                break
            time.sleep(0.05)
        self.pid = self.proc.pid

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        if self.alive():
            self.proc.kill()
            self.proc.wait(timeout=10)


@pytest.fixture
def sleeper():
    s = _Sleeper(marker=r"C:\fake\path\llama-server.exe", port=18724)
    yield s
    s.kill()


def test_pid_alive_dead_pid_is_false():
    """审计原始缺陷回归：中文 Windows 下 tasklist 解析缺陷曾把不存在 PID 判活。"""
    assert runtime._pid_alive(999999) is False
    assert runtime._pid_alive(-1) is False
    assert runtime._pid_alive(0) is False
    assert runtime._pid_alive(os.getpid()) is True


def test_pid_record_roundtrip_records_creation_time(tmp_path, sleeper):
    """start() 登记的 pid.json 含启动时间/命令行/端口（防 PID 复用的身份要素）。"""
    rec = {
        "pid": sleeper.pid,
        "server_path": r"C:\fake\path\llama-server.exe",
        "image_path": runtime._pid_image_path(sleeper.pid),
        "cmdline": [r"C:\fake\path\llama-server.exe", "--port", "18724"],
        "port": 18724,
        "process_start_id": runtime._pid_start_id(sleeper.pid),
        "owned": True,
        "api_base": "http://127.0.0.1:18724/v1",
    }
    assert rec["process_start_id"], "无法读取子进程创建时间"
    store.save_pid(tmp_path, rec)
    ours, why = runtime._is_ours(store.load_pid(tmp_path))
    assert ours is True, why
    assert str(sleeper.pid) in why


def test_pid_reuse_different_start_time_rejects_stop(tmp_path, sleeper):
    """PID 复用场景①：同 PID、不同进程创建时间 → 拒绝停止，进程存活不受伤。"""
    rec = {
        "pid": sleeper.pid,
        "server_path": r"C:\fake\path\llama-server.exe",
        "image_path": runtime._pid_image_path(sleeper.pid),
        "cmdline": [r"C:\fake\path\llama-server.exe", "--port", "18724"],
        "port": 18724,
        "process_start_id": "win:1234567890",  # 与真实创建时间不匹配
        "owned": True,
    }
    store.save_pid(tmp_path, rec)
    ours, why = runtime._is_ours(rec)
    assert ours is False
    assert "复用" in why or "启动时间" in why
    result = runtime.stop_managed(tmp_path)
    assert result == "foreign"
    assert sleeper.alive(), "身份不符的进程被误杀！"
    assert not store.pid_path(tmp_path).exists()  # 过期记录已作废


def test_pid_reuse_different_cmdline_rejects_stop(tmp_path, sleeper):
    """PID 复用场景②：同 PID、记录的 server_path 不在真实命令行 → 拒绝停止。"""
    rec = {
        "pid": sleeper.pid,
        "server_path": r"C:\totally\other\program.exe",  # 子进程命令行不含它
        "image_path": r"C:\totally\other\program.exe",
        "process_start_id": runtime._pid_start_id(sleeper.pid),  # 时间吻合
        "owned": True,
        "port": 18724,
    }
    store.save_pid(tmp_path, rec)
    ours, why = runtime._is_ours(rec)
    assert ours is False
    assert "其他程序" in why
    assert runtime.stop_managed(tmp_path) == "foreign"
    assert sleeper.alive()


def test_unverifiable_identity_conservatively_kept(tmp_path, sleeper, monkeypatch):
    """无法读取命令行时保守拒绝触碰：不杀进程，也不盲目删除记录。"""
    rec = {
        "pid": sleeper.pid,
        "server_path": r"C:\fake\path\llama-server.exe",
        "image_path": runtime._pid_image_path(sleeper.pid),
        "process_start_id": runtime._pid_start_id(sleeper.pid),
        "cmdline": [r"C:\fake\path\llama-server.exe"],
        "port": 18724,
        "owned": True,
    }
    store.save_pid(tmp_path, rec)
    monkeypatch.setattr(runtime, "_pid_cmdline", lambda pid, timeout=5: "")
    result = runtime.stop_managed(tmp_path)
    assert result == "unverified"
    assert sleeper.alive()
    assert store.pid_path(tmp_path).exists()  # 记录保留待人工核查


def test_owned_process_is_stopped_end_to_end(tmp_path, sleeper):
    """身份完全吻合的自有进程才会被停止（含强杀前的二次身份复验）。"""
    rec = {
        "pid": sleeper.pid,
        "server_path": r"C:\fake\path\llama-server.exe",
        "image_path": runtime._pid_image_path(sleeper.pid),
        "process_start_id": runtime._pid_start_id(sleeper.pid),
        "cmdline": [r"C:\fake\path\llama-server.exe", "--port", "18724",
                    "--alias", "hymt2-local"],
        "port": 18724,
        "owned": True,
    }
    store.save_pid(tmp_path, rec)
    result = runtime.stop_managed(tmp_path)
    assert result == "stopped"
    assert not sleeper.alive()
    assert not store.pid_path(tmp_path).exists()


def test_external_shared_server_never_stopped(tmp_path, sleeper, mock_proxy):
    """外部共享服务器（owned=False）：探测可用则复用其 api_base，绝不停止；
    --stop-local 语义（stop_managed）返回 external 且进程不受任何影响。"""
    # 用 stub HTTP 服务器冒充共享 llama-server 的健康端点
    srv = _StubLLMServer(phases=("ready",))
    rec = {
        "pid": sleeper.pid,
        "server_path": r"C:\fake\path\llama-server.exe",
        "owned": False,  # 用户手动启动的共享实例
        "api_base": srv.api_base,
        "port": srv.port,
    }
    store.save_pid(tmp_path, rec)
    try:
        assert runtime.stop_managed(tmp_path) == "external"
        assert sleeper.alive()
        assert store.pid_path(tmp_path).exists()  # 共享记录保留，可继续复用
        # running_healthy 只探测不停止：健康 → 返回 api_base
        assert runtime.running_healthy(tmp_path) == srv.api_base
        assert store.pid_path(tmp_path).exists()
    finally:
        srv.close()


def test_running_healthy_stops_only_owned_unhealthy(tmp_path, sleeper):
    """自有进程但不健康 → 停掉并清记录；进程已退出的过期记录 → 清理不误杀。"""
    # 场景：记录的 PID 已退出（stale）
    dead_pid = max(999990, os.getpid() + 123456)
    while runtime._pid_alive(dead_pid):  # 找一个确定不存在的 PID
        dead_pid += 1
    rec = {
        "pid": dead_pid, "server_path": "x", "owned": True,
        "process_start_id": "win:1", "port": 18725,
    }
    store.save_pid(tmp_path, rec)
    assert runtime.running_healthy(tmp_path) is None
    assert not store.pid_path(tmp_path).exists()
    assert sleeper.alive()  # 与记录无关的进程绝不受影响


def test_task_cancel_does_not_stop_local_server(tmp_path, monkeypatch):
    """取消翻译任务绝不触碰 llama-server：TASK.stop() 全程不调用 runtime.stop_managed。"""
    calls: list[tuple] = []

    def _spy(root, *a, **kw):
        calls.append((root, a, kw))
        return "stopped"

    monkeypatch.setattr(runtime, "stop_managed", _spy)
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path / "runs")
    (tmp_path / "runs").mkdir(exist_ok=True)
    books = tmp_path / "books"
    books.mkdir(exist_ok=True)
    (books / "book.epub").write_bytes(b"x")
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last.json")

    class FakeProc:
        pid = 4321
        stdout = types.SimpleNamespace(readline=lambda: "")

        def wait(self):
            return 0

        def poll(self):
            return 0

        def send_signal(self, sig):
            pass

        def terminate(self):
            pass

        def kill(self):
            pass

    tm = server.TaskManager()
    monkeypatch.setattr(server, "TASK", tm)
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    payload = {"book": "book.epub", "model_source": "local",
               "api_base": "http://127.0.0.1:18724/v1", "model_name": "hymt2-local",
               "api_key": "local", "book_name": "book.epub"}

    async def scenario():
        # 直接走 TaskManager.start（绕过路由层健康门禁，专注验证「取消不杀服务」）
        await tm.start(dict(payload, book=str(books / "book.epub")), resume=False)
        await asyncio.wait_for(tm.stop(), timeout=10)
        if tm._reader_task is not None:
            await asyncio.wait_for(tm._reader_task, timeout=10)

    asyncio.run(scenario())
    assert calls == [], "任务取消路径触碰了 llama-server 管理接口！"
    assert tm.state == "idle"


# ---------------------------------------------------------------------------
# 4. 电源管理（Windows API 调用层断言；Linux/macOS mock）
# ---------------------------------------------------------------------------

_ES_DISPLAY_REQUIRED = 0x00000002


class _FakeKernel32:
    """记录 SetThreadExecutionState 调用参数的 kernel32 替身。"""

    instances: list["_FakeKernel32"] = []

    def __init__(self, *a, **kw):
        self.calls: list[int] = []
        self.SetThreadExecutionState = self._make_fn()
        _FakeKernel32.instances.append(self)

    def _make_fn(self):
        holder = self

        class _Fn:
            argtypes = None
            restype = None

            def __call__(self, flags):
                holder.calls.append(flags)
                return flags  # 非零 = 成功

        return _Fn()


def test_keepawake_windows_acquire_and_release(monkeypatch):
    """任务开始（start）持有 ES_CONTINUOUS|ES_SYSTEM_REQUIRED；
    任务结束（stop）只留 ES_CONTINUOUS 清除其余标志；全程无 ES_DISPLAY_REQUIRED。"""
    _FakeKernel32.instances.clear()
    # 跨平台：Linux/macOS 上 ctypes 没有 WinDLL 属性（raising=False 才能打桩），
    # 且需强制 keep_awake 走 Windows 分支（与下方 darwin/linux 用例同一手法）
    monkeypatch.setattr(ka.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", _FakeKernel32, raising=False)
    k = ka.KeepAwake()
    k.start()
    assert k._handle is True
    k.stop()
    assert k._handle is None
    assert _FakeKernel32.instances, "start/stop 均未调用 SetThreadExecutionState"
    all_calls = [c for inst in _FakeKernel32.instances for c in inst.calls]
    assert all_calls[0] == (ka._ES_CONTINUOUS | ka._ES_SYSTEM_REQUIRED), (
        "start 必须且只能设置 ES_CONTINUOUS|ES_SYSTEM_REQUIRED")
    assert all_calls[-1] == ka._ES_CONTINUOUS, "stop 必须只传 ES_CONTINUOUS 清除标志"
    for flags in all_calls:
        assert not flags & _ES_DISPLAY_REQUIRED, "违规设置 ES_DISPLAY_REQUIRED（应允许息屏）"
    assert all(isinstance(c, int) and 0 <= c <= 0xFFFFFFFF for c in all_calls)


def test_keepawake_start_failure_never_breaks_translation(monkeypatch):
    """声明失败（返回 0）时只打日志，翻译继续，绝不抛异常。"""
    class _FailK32:
        def __init__(self, *a, **kw):
            self.SetThreadExecutionState = lambda flags: 0  # 失败
            self.SetThreadExecutionState.argtypes = None
            self.SetThreadExecutionState.restype = None

    monkeypatch.setattr(ka.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", _FailK32, raising=False)
    k = ka.KeepAwake()
    k.start()  # 不应抛
    assert k._handle is None
    k.stop()  # 幂等


def test_keepawake_macos_uses_caffeinate_is_w_pid(monkeypatch):
    """macOS：caffeinate -is -w <pid>；绝不包含 -d（允许息屏）；stop 终止子进程。"""
    spawned: list[list[str]] = []
    terminated: list[bool] = []

    class FakePopen:
        def __init__(self, cmd, **kw):
            spawned.append(list(cmd))
            self.pid = 999999

        def terminate(self):
            terminated.append(True)

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(ka.sys, "platform", "darwin")
    monkeypatch.setattr(ka.shutil, "which", lambda name: "/usr/bin/caffeinate")
    monkeypatch.setattr(ka.subprocess, "Popen", FakePopen)
    k = ka.KeepAwake()
    k.start()
    assert spawned and spawned[0][:2] == ["caffeinate", "-is"]
    assert spawned[0][2] == "-w" and spawned[0][3] == str(os.getpid())
    assert "-d" not in spawned[0], "caffeinate 不得使用 -d（防息屏）"
    assert "dims" not in spawned[0]
    k.stop()
    assert terminated == [True]
    assert k._handle is None


def test_keepawake_linux_systemd_inhibit_cli(monkeypatch):
    """Linux（无 logind D-Bus 时回退 systemd-inhibit CLI）：--what=sleep 只挡睡眠。"""
    spawned: list[list[str]] = []

    class FakePopen:
        def __init__(self, cmd, **kw):
            spawned.append(list(cmd))
            self.pid = 88888

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(ka.sys, "platform", "linux")
    # D-Bus 直连失败（本机无 /run/systemd/private 或非 systemd）
    monkeypatch.setattr(ka.KeepAwake, "_logind_inhibit_fd", lambda self: None)
    monkeypatch.setattr(ka.shutil, "which",
                        lambda name: "/usr/bin/systemd-inhibit" if name == "systemd-inhibit" else None)
    monkeypatch.setattr(ka.subprocess, "Popen", FakePopen)
    k = ka.KeepAwake()
    k.start()
    assert spawned, "Linux 未启动任何电源抑制器"
    cmd = spawned[0]
    assert Path(cmd[0]).name == "systemd-inhibit"
    assert "--what=sleep" in cmd, "logind inhibitor 必须只声明 sleep（不挡息屏）"
    k.stop()


def test_keepawake_linux_dbus_inhibitor_fd_held_and_released(monkeypatch):
    """Linux logind D-Bus inhibitor：start 持有 fd，stop 关闭 fd（释放抑制器）。"""
    read_fd, write_fd = os.pipe()  # 用真实 fd 验证关闭语义
    os.close(write_fd)
    monkeypatch.setattr(ka.sys, "platform", "linux")
    monkeypatch.setattr(ka.KeepAwake, "_logind_inhibit_fd", lambda self: read_fd)
    k = ka.KeepAwake()
    k.start()
    assert k._fd == read_fd
    k.stop()
    assert k._fd is None
    with pytest.raises(OSError):
        os.fstat(read_fd)  # fd 已被关闭 → 抑制器已释放


def test_keepawake_power_held_for_whole_task_scope(monkeypatch):
    """with KeepAwake() 作用域 = 任务执行期：进入获取、退出（含异常）释放。"""
    _FakeKernel32.instances.clear()
    monkeypatch.setattr(ka.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", _FakeKernel32, raising=False)
    with ka.KeepAwake() as power:
        assert power._handle is True
    acquired = _FakeKernel32.instances[0].calls
    assert acquired and acquired[0] == (ka._ES_CONTINUOUS | ka._ES_SYSTEM_REQUIRED)
    released = _FakeKernel32.instances[-1].calls
    assert released and released[-1] == ka._ES_CONTINUOUS
    # 异常退出路径同样释放
    with pytest.raises(RuntimeError):
        with ka.KeepAwake():
            raise RuntimeError("翻译中崩溃（如服务断连）")
    assert _FakeKernel32.instances[-1].calls[-1] == ka._ES_CONTINUOUS


# ---------------------------------------------------------------------------
# 5. 服务器异常退出 → 检查点已保存 → 恢复后可续译（第 21/27 段事实固化）
# ---------------------------------------------------------------------------


class _RecordingModel:
    """离线确定性翻译器替身。"""

    def __init__(self, key, language, **kwargs):
        self.language = language
        self.calls: list[str] = []
        self.context_list: list[str] = []
        self.context_translated_list: list[str] = []
        self.context_paragraph_limit = 3
        self.glossary = None

    def translate(self, text, *args, **kwargs):
        self.calls.append(text)
        return f"ZH：{text}"

    def save_context(self, text, t_text):
        self.context_list.append(text)
        self.context_translated_list.append(t_text)
        if len(self.context_list) > self.context_paragraph_limit:
            self.context_list.pop(0)
            self.context_translated_list.pop(0)

    def set_glossary(self, terms):
        self.glossary = terms or None


def _build_epub(path: Path, paragraphs: list[str], *, lang="zh") -> None:
    book = epub.EpubBook()
    book.set_identifier("mollibrary-runtime-power")
    book.set_title("Runtime Power Test")
    book.set_language(lang)
    ch = epub.EpubHtml(title="c1", file_name="c1.xhtml", lang=lang)
    ch.content = "<html><body>" + "".join(f"<p>{p}</p>" for p in paragraphs) + "</body></html>"
    book.add_item(ch)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch]
    book.toc = [ch]
    epub.write_epub(str(path), book, {})


def _chapter_texts(epub_path: Path, file_name="c1.xhtml") -> list[str]:
    book = epub.read_epub(str(epub_path))
    item = next(i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name)
    return [p.get_text() for p in BeautifulSoup(item.content, "html.parser").find_all("p")]


def _build_27_paragraphs() -> list[str]:
    return [
        (
            f"第{i + 1}段第一句展开一个关于电源管理与服务生命周期的具体场景描述。"
            f"第{i + 1}段第二句补充检查点持久化与恢复续译的工程细节说明。"
            f"第{i + 1}段第三句收束本段内容。"
        )
        for i in range(27)
    ]


def test_server_death_at_21_of_27_saves_checkpoint_and_resumes(tmp_path):
    """已知事实固化：服务在第 21 段（index 20）崩溃 → 检查点已保存 20 段 →
    服务恢复后续译完成，且前 20 段零重翻。"""
    paras = _build_27_paragraphs()
    max_seg = 24

    # 基线：完整无中断的一次翻译
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    _build_epub(fresh_dir / "book.epub", paras)
    fresh = EPUBBookLoader(str(fresh_dir / "book.epub"), _RecordingModel, "k",
                           False, "simplified chinese", max_segment_chars=max_seg)
    fresh.make_bilingual_book()
    fresh_output = _chapter_texts(fresh_dir / "book_bilingual.epub")

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    src = run_dir / "book.epub"
    _build_epub(src, paras)

    from book_maker.text_segmenter import split_long_text
    p21_first_seg = split_long_text(paras[20], max_seg)[0]

    class ServerDiesAt21(_RecordingModel):
        """模拟 llama-server 在第 21 段首子段时崩溃/被停止。"""

        def translate(self, text, *args, **kwargs):
            if text == p21_first_seg:
                raise ServiceUnavailableError(
                    "translation service returned no usable text after 5 attempts: "
                    "connection refused (llama-server exited)")
            return super().translate(text, *args, **kwargs)

    loader1 = EPUBBookLoader(str(src), ServerDiesAt21, "k", False,
                             "simplified chinese", max_segment_chars=max_seg)
    loader1.model_identifier = "offline-model"
    with pytest.raises(SystemExit) as exc_info:
        loader1.make_bilingual_book()
    assert exc_info.value.code == 1  # 服务错误：非 0 退出码（WebUI 可归因）

    # 检查点已保存：恰好 20 段（第 21 段绝不写入空/半截译文）
    bin_path = Path(loader1.bin_path)
    from book_maker.checkpoint import inspect_checkpoint
    info = inspect_checkpoint(bin_path)
    assert info["status"] == "ok"
    assert info["count"] == 20

    # 恢复续译：服务已恢复（换回正常模型）
    loader2 = EPUBBookLoader(str(src), _RecordingModel, "k", True,
                             "simplified chinese", max_segment_chars=max_seg)
    loader2.model_identifier = "offline-model"
    assert loader2.checkpoint_status == "loaded"
    loader2.make_bilingual_book()

    # 前 20 段零重翻；最终成品与无中断基线完全一致
    from book_maker.text_segmenter import split_long_text as _s
    completed_segments = {seg for text in paras[:20] for seg in _s(text, max_seg)}
    assert set(loader2.translate_model.calls).isdisjoint(completed_segments)
    assert _chapter_texts(run_dir / "book_bilingual.epub") == fresh_output
    assert inspect_checkpoint(bin_path)["count"] == 27


def test_txt_loader_rejects_empty_translation_and_preserves_checkpoint(tmp_path):
    """TXT：服务返回空译文 → 绝不写入检查点，已成功批次保留，退出码 1。"""
    txt = tmp_path / "book.txt"
    lines = [f"第{i}行需要翻译的正文内容。" for i in range(1, 31)]  # 3 批（batch_size=10）
    txt.write_text("\n".join(lines), encoding="utf-8")

    class EmptyAtBatch3(_RecordingModel):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.n = 0

        def translate(self, text, *args, **kwargs):
            self.n += 1
            if self.n == 3:
                return ""  # 服务故障：空译文
            return super().translate(text, *args, **kwargs)

    loader = TXTBookLoader(str(txt), EmptyAtBatch3, "k", False, "simplified chinese")
    with pytest.raises(SystemExit) as exc_info:
        loader.make_bilingual_book()
    assert exc_info.value.code == 1
    bin_path = tmp_path / ".book.txt.progress.bin"
    assert bin_path.is_file()  # 检查点已保存（先落盘再退出）
    content = bin_path.read_text(encoding="utf-8")
    # 检查点按批存储（batch_size=10）：恰好保存前两批，第三批（空译文）绝不混入
    expected = "\n".join([
        "ZH：" + "\n".join(lines[0:10]),
        "ZH：" + "\n".join(lines[10:20]),
    ])
    assert content == expected
    assert "第21行" not in content  # 失败批次未写入
    assert loader.translate_model.n == 3  # 空译文立即短路，不再继续


def test_srt_loader_rejects_empty_translation_and_preserves_checkpoint(tmp_path):
    """SRT：服务返回空译文 → 拒绝写检查点，已成功部分保留。"""
    srt = tmp_path / "book.srt"
    blocks = []
    for i in range(1, 13):
        blocks.append(f"{i}\n00:00:{i:02d},000 --> 00:00:{i + 1:02d},000\n第{i}句台词内容。\n")
    srt.write_text("\n".join(blocks), encoding="utf-8")

    class EmptyImmediately(_RecordingModel):
        def translate(self, text, *args, **kwargs):
            return ""  # 服务故障：所有请求都空

    loader = SRTBookLoader(str(srt), EmptyImmediately, "k", False, "simplified chinese")
    with pytest.raises(SystemExit) as exc_info:
        loader.make_bilingual_book()
    assert exc_info.value.code == 1
    bin_path = tmp_path / ".book.srt.progress.bin"
    assert bin_path.is_file()  # 检查点已保存（先落盘再退出）
    content = bin_path.read_text(encoding="utf-8")
    # 首块即空 → 检查点没有任何条目（空串）或仅含非空条目，绝无空译文混入
    parts = content.split("===") if content else []
    assert all(part.strip() for part in parts)


def test_chatgptapi_translate_raises_service_error_instead_of_empty(monkeypatch):
    """ChatGPTAPI.translate：重试耗尽后抛 ServiceUnavailableError（带标记），
    绝不静默返回空串；末次失败不再无意义 sleep。"""

    from book_maker.translator import chatgptapi_translator as mod

    sleeps: list[float] = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))

    # 场景①：get_translation 持续抛错（服务断连）→ 5 次尝试、4 次退避、快速失败
    tr = mod.ChatGPTAPI("sk-test-0123456789abcdef", "simplified chinese",
                        api_base="https://api.example.com/v1")

    def _always_fail(text):
        raise RuntimeError("Connection error.")

    monkeypatch.setattr(tr, "get_translation", _always_fail)
    t0 = time.monotonic()
    with pytest.raises(ServiceUnavailableError) as exc_info:
        tr.translate("hello", needprint=False)
    elapsed = time.monotonic() - t0
    assert SERVICE_UNAVAILABLE_MARK in str(exc_info.value)
    assert elapsed < 3  # 末次失败快速返回（原实现会先 sleep 32s）
    assert len(sleeps) == 4  # 5 次尝试之间只有 4 次退避

    # 场景②：服务"成功"返回空内容 → 同样立即抛服务错误，0 次额外 sleep
    sleeps.clear()
    tr2 = mod.ChatGPTAPI("sk-test-0123456789abcdef", "simplified chinese",
                         api_base="https://api.example.com/v1")
    monkeypatch.setattr(tr2, "get_translation", lambda text: "")
    with pytest.raises(ServiceUnavailableError):
        tr2.translate("hello", needprint=False)
    assert sleeps == []
    assert tr2.total_failures >= 1


def test_chatgptapi_translate_success_path_unchanged(monkeypatch):
    from book_maker.translator import chatgptapi_translator as mod
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    tr = mod.ChatGPTAPI("sk-test-0123456789abcdef", "simplified chinese",
                        api_base="https://api.example.com/v1")
    monkeypatch.setattr(tr, "get_translation", lambda text: "你好世界")
    assert tr.translate("hello", needprint=False) == "你好世界"


# ---------------------------------------------------------------------------
# 6. WebUI 健康门禁：失败不得开始翻译 + 服务/翻译错误区分
# ---------------------------------------------------------------------------


@pytest.fixture
def webui_env(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    books = tmp_path / "books"
    books.mkdir()
    (books / "book.epub").write_bytes(b"x")
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local_model.json")
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last.json")
    isolated_log = logging.Logger("webui.runtime_power", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return tmp_path


def test_task_start_local_blocked_when_service_unhealthy(webui_env, monkeypatch, free_dead_port):
    """健康门禁：服务不可达 → 503，翻译任务绝不启动。"""
    lm = webui_env / "local_model.json"
    lm.write_text(json.dumps({
        "schema": "mollibrary-local-model-v1", "enabled": True,
        "api_base": f"http://127.0.0.1:{free_dead_port}/v1", "model": "hymt2-local",
    }), encoding="utf-8")
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", f"http://127.0.0.1:{free_dead_port}/v1")
    # 收紧门禁时长，测试快速完成
    monkeypatch.setattr(server, "LOCAL_HEALTH_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(server, "LOCAL_HEALTH_TOTAL_TIMEOUT_S", 2.0)

    started: list[dict] = []

    class FakeTask:
        async def start(self, payload, resume=None, on_complete=None):
            started.append(payload)
            return {"state": "running"}

    monkeypatch.setattr(server, "TASK", FakeTask())
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(server.task_start(server.StartPayload(
            book="book.epub", model_source="local")))
    assert exc_info.value.status_code == 503
    assert "健康检查失败" in str(exc_info.value.detail) or "健康检查" in str(exc_info.value.detail)
    assert started == [], "健康检查失败仍然开始了翻译！"


def test_task_start_local_proceeds_when_ready(webui_env, monkeypatch):
    """健康门禁通过（/health + /v1/models 均就绪）→ 正常启动并使用实时地址。"""
    srv = _StubLLMServer(phases=("ready",))
    try:
        lm = webui_env / "local_model.json"
        lm.write_text(json.dumps({
            "schema": "mollibrary-local-model-v1", "enabled": True,
            "api_base": srv.api_base, "model": "hymt2-local",
        }), encoding="utf-8")
        monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", srv.api_base)
        monkeypatch.setattr(server, "LOCAL_HEALTH_MAX_ATTEMPTS", 2)
        monkeypatch.setattr(server, "LOCAL_HEALTH_TOTAL_TIMEOUT_S", 5.0)

        started: list[dict] = []

        class FakeTask:
            async def start(self, payload, resume=None, on_complete=None):
                started.append(payload)
                return {"state": "running"}

        monkeypatch.setattr(server, "TASK", FakeTask())
        r = asyncio.run(server.task_start(server.StartPayload(
            book="book.epub", model_source="local")))
        assert r["state"] == "running"
        assert started and started[0]["api_base"] == srv.api_base
        assert started[0]["model_name"] == "hymt2-local"
    finally:
        srv.close()


def test_local_model_health_endpoint_reports_dead_service(webui_env, monkeypatch, free_dead_port):
    lm = webui_env / "local_model.json"
    lm.write_text(json.dumps({
        "api_base": f"http://127.0.0.1:{free_dead_port}/v1", "model": "hymt2-local",
    }), encoding="utf-8")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    monkeypatch.setattr(server, "LOCAL_HEALTH_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(server, "LOCAL_HEALTH_TOTAL_TIMEOUT_S", 2.0)
    out = asyncio.run(server.local_model_health())
    assert out["available"] is True
    assert out["healthy"] is False
    assert "重启" in out["hint"]


def test_local_model_state_probe_field(webui_env, monkeypatch, free_dead_port):
    """local_model_state(probe=True)：healthy 字段真实反映存活（dead port → False）。"""
    lm = webui_env / "local_model.json"
    lm.write_text(json.dumps({"api_base": f"http://127.0.0.1:{free_dead_port}/v1"}),
                  encoding="utf-8")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    st = server.local_model_state(probe=True, probe_timeout=0.5)
    assert st["healthy"] is False
    st2 = server.local_model_state(probe=False)
    assert st2["healthy"] is None  # 未探测时不虚报


def test_classify_failure_distinguishes_service_vs_translation():
    cause, summary = server.classify_failure(
        ["SERVICE_UNAVAILABLE::translation service returned no usable text after "
         "5 attempts: connection refused"], 1)
    assert cause == "service"
    assert "服务错误" in summary and "续译" in summary
    # 翻译错误（原文问题）不误归为服务错误
    cause2, _ = server.classify_failure(["ValueError: 第 8 段原文为空"], 1)
    assert cause2 != "service"


# ---------------------------------------------------------------------------
# 7. 大日志有界读取 + verbosity 降级 + 启停细节
# ---------------------------------------------------------------------------


def test_log_reads_are_bounded_on_large_files(tmp_path):
    """1.52GB 级现场日志的防 OOM 回归：头/尾读取有界，绝不整文件 read_text。"""
    log_dir = tmp_path / ".llm-cache" / "logs"
    log_dir.mkdir(parents=True)
    log_file = log_dir / "llama-server.log"
    big_line = "x" * 200 + "\n"
    with open(log_file, "w", encoding="utf-8") as f:
        f.write("HEAD offloaded 16/33 layers to GPU\n")
        for i in range(4200):
            f.write(big_line)  # >800KB 头部 + 中部噪声
        f.write("TAIL last line after long run\n")
    assert log_file.stat().st_size > 800 * 1024
    head = runtime._read_log_head(tmp_path)
    assert len(head.encode("utf-8")) <= runtime.LOG_HEAD_MAX_BYTES
    assert "offloaded" in head
    tail = runtime.log_tail(tmp_path, n=3)
    assert "TAIL last line" in tail
    assert "offloaded" not in tail  # 尾读只取末尾窗口
    tail_all = runtime.log_tail(tmp_path)
    assert len(tail_all.encode("utf-8")) <= runtime.LOG_TAIL_MAX_BYTES + len(tail_all.splitlines()) * 8


def test_build_args_default_verbosity_allows_offload_evidence(monkeypatch):
    """GPU 模式默认 --verbosity 4：真机（RX 580 / RADV POLARIS10，官方 b12812
    Vulkan 二进制）验证 using device / offloaded 证据行只在 verbosity=4 输出，
    旧默认 3 会让 verify_offload 误报「日志未确认模型使用 Vulkan 设备」；
    全量 trace 日志（曾撑到 1.52GB）改由 _drain_server_log 过滤流式落盘兜底。
    BBM_LLM_LOG_VERBOSITY 仍可覆盖。"""
    args = runtime.build_args("srv", "model.gguf", "127.0.0.1", 8724,
                              4096, 1, 4, "vulkan", 16)
    assert args[args.index("--verbosity") + 1] == "4"
    monkeypatch.setenv("BBM_LLM_LOG_VERBOSITY", "2")
    args2 = runtime.build_args("srv", "model.gguf", "127.0.0.1", 8724,
                               4096, 1, 4, "vulkan", 16)
    assert args2[args2.index("--verbosity") + 1] == "2"
    args_cpu = runtime.build_args("srv", "model.gguf", "127.0.0.1", 8724,
                                  4096, 1, 4, "cpu", 0)
    assert "--verbosity" not in args_cpu and "--n-gpu-layers" not in args_cpu


# ---------------------------------------------------------------------------
# 7b. 过滤流式日志：证据落盘 / 请求噪声零落盘 / 管道不反压 / 落盘硬顶
# ---------------------------------------------------------------------------

_SYNTHETIC_PROMPT_MARKER = "TRANS-SYNTHETIC-MARKER-7f3a9c"


def _fake_llama_server_script(junk_lines=0):
    """按官方 b12812 verbosity=4 的真实行格式（"<ts> <I/W/E> 组件: 消息"）
    输出替身日志：验收证据行 + 每请求噪声（prompt/sampler/token 细节，
    内嵌合成标记）+ 收尾错误行。"""
    lines = [
        "import sys",
        "w = sys.stdout.write",
        "w('0.00.052.935 I cmn  common_param: common_params_print_info: verbosity = 4\\n')",
        "w('0.00.053.172 I cmn  common_param: system_info: n_threads = 4 / 6 | Vulkan = 1\\n')",
        "w('0.00.053.125 I cmn  common_param:   - Vulkan0 : AMD Radeon RX 580 2048SP (RADV POLARIS10) (16384 MiB, 15577 MiB free)\\n')",
        "w('0.00.446.464 I llama_prepare_model_devices: using device Vulkan0 (AMD Radeon RX 580 2048SP (RADV POLARIS10)) (0000:01:00.0) - 15577 MiB free\\n')",
        "w('0.00.671.250 I load_tensors: offloaded 16/33 layers to GPU\\n')",
        "w('0.00.671.255 I load_tensors:      Vulkan0 model buffer size =   608.77 MiB\\n')",
        "w('0.01.999.133 I srv  server_on_li: listening on http://127.0.0.1:8724\\n')",
        "w('0.02.023.231 I slot   operator(): id  0 | task 0 | prompt: \"(%s Vulkan error failed) must never reach the log\"\\n')" % _SYNTHETIC_PROMPT_MARKER,
        "w('0.02.023.154 I slot launch_slot_: id  0 | task -1 | sampler chain: logits -> top-k -> top-p\\n')",
        "w('0.03.380.940 I slot print_timing: id  0 | task 0 | prompt eval time = 381.96 ms / 22 tokens\\n')",
        "w('0.03.381.020 I srv  update_slots: all slots are idle\\n')",
    ]
    if junk_lines:
        lines += [
            "for i in range(%d):" % junk_lines,
            "    w('8065.08.626.740 I slot   operator(): id  0 | task %d | next token detail %d\\n' % (i, i))",
        ]
    lines += [
        "w('0.04.000.000 E srv  server_on_li: error: failed to bind HTTP server socket (address already in use)\\n')",
        "sys.stdout.flush()",
    ]
    return "\n".join(lines) + "\n"


def _spawn_with_runtime_drain(script, log_path):
    """用 runtime.start 同款管道机制派生替身 llama-server（本测试自建、用完即杀），
    并挂上真实的过滤排水线程。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "wb") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT)
        try:
            drain = threading.Thread(target=runtime._drain_server_log,
                                     args=(proc, log_file), daemon=True)
            drain.start()
            proc.wait(timeout=60)
            assert proc.returncode == 0, "替身服务器进程未能完整排空 stdout"
            drain.join(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    return drain


def test_log_drain_keeps_evidence_and_drops_request_noise(tmp_path):
    """过滤流式日志回归：verbosity=4 才有的验收证据行必须落盘（using device /
    offloaded / vulkan 枚举 / listening / error），而 prompt、sampler、
    print_timing 等每请求细节与合成标记绝不落盘。"""
    log_path = tmp_path / ".llm-cache" / "logs" / "llama-server.log"
    drain = _spawn_with_runtime_drain(_fake_llama_server_script(junk_lines=2000), log_path)
    assert not drain.is_alive()
    text = log_path.read_text(encoding="utf-8")
    assert "using device Vulkan0 (AMD Radeon RX 580 2048SP (RADV POLARIS10))" in text
    assert "offloaded 16/33 layers" in text
    assert "Vulkan0 model buffer size" in text
    assert "server_on_li: listening on http://127.0.0.1:8724" in text
    assert "E srv  server_on_li: error: failed to bind" in text
    assert "system_info" in text
    assert _SYNTHETIC_PROMPT_MARKER not in text, "prompt 细节泄漏进日志！"
    assert "sampler chain" not in text
    assert "print_timing" not in text
    assert "next token detail" not in text
    assert "all slots are idle" not in text


def test_log_drain_never_blocks_child_on_full_pipe(tmp_path):
    """反压回归：替身 llama-server 连写约 9MB（远超管道 64KB 缓冲）的每请求
    噪声时，排水线程必须持续读空至 EOF —— 子进程正常退出（exit 0），
    噪声零落盘且证据行不丢。"""
    log_path = tmp_path / ".llm-cache" / "logs" / "llama-server.log"
    drain = _spawn_with_runtime_drain(_fake_llama_server_script(junk_lines=200000), log_path)
    assert not drain.is_alive()
    text = log_path.read_text(encoding="utf-8")
    assert "offloaded 16/33 layers" in text
    assert _SYNTHETIC_PROMPT_MARKER not in text
    assert "next token detail" not in text
    assert log_path.stat().st_size < 100_000


def test_log_drain_enforces_hard_write_cap(tmp_path, monkeypatch):
    """落盘硬顶回归：所有行都命中保留规则持续涌入时，文件大小被
    LOG_WRITE_MAX_BYTES 截断；超顶后排水线程仍读空管道直至 EOF，
    子进程照常退出、绝不被反压卡死。"""
    monkeypatch.setattr(runtime, "LOG_WRITE_MAX_BYTES", 64 * 1024)
    script = "\n".join([
        "import sys",
        "w = sys.stdout.write",
        "for i in range(20000):",
        "    w('0.00.100.000 W ggml_vulkan: kept warn line %d padding padding padding\\n' % i)",
        "w('0.01.000.000 I load_tensors: offloaded 16/33 layers to GPU\\n')",
        "sys.stdout.flush()",
    ]) + "\n"
    log_path = tmp_path / ".llm-cache" / "logs" / "llama-server.log"
    drain = _spawn_with_runtime_drain(script, log_path)
    assert not drain.is_alive()
    size = log_path.stat().st_size
    assert size <= 64 * 1024, "过滤后落盘越过硬顶：%d bytes" % size
    text = log_path.read_text(encoding="utf-8")
    assert "kept warn line" in text  # 截断前确有内容落盘


def _write_llama_log(tmp_path, text):
    lp = runtime.log_path(tmp_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(text, encoding="utf-8")
    return lp


def test_verify_offload_accepts_filtered_evidence(tmp_path, monkeypatch):
    """过滤日志含完整证据（设备行 + 卸载行）→ 通过并核对设备名。"""
    monkeypatch.setattr(runtime, "VERIFY_EVIDENCE_RESCAN_S", 0.0)
    _write_llama_log(
        tmp_path,
        "0.00.446.464 I llama_prepare_model_devices: using device Vulkan0 "
        "(AMD Radeon RX 580 2048SP (RADV POLARIS10)) (0000:01:00.0) - 15577 MiB free\n"
        "0.00.671.250 I load_tensors: offloaded 16/33 layers to GPU\n")
    gpu, ratio = runtime.verify_offload(
        tmp_path, "gpu", "vulkan",
        expect_gpu_name="AMD Radeon RX 580 2048SP (RADV POLARIS10)")
    assert gpu == "AMD Radeon RX 580 2048SP (RADV POLARIS10)"
    assert ratio == "16/33"


def test_verify_offload_custom_verbosity_without_evidence_fails(tmp_path, monkeypatch):
    """自定义 BBM_LLM_LOG_VERBOSITY=3 时日志本就没有设备/卸载证据行：
    重扫窗口耗尽后必须如实失败，绝不误报成功（GPU 验收纪律）。"""
    monkeypatch.setattr(runtime, "VERIFY_EVIDENCE_RESCAN_S", 0.0)
    _write_llama_log(
        tmp_path,
        "0.01.999.133 I srv  server_on_li: listening on http://127.0.0.1:8724\n"
        "0.02.023.231 I slot   operator(): id  0 | task 0 | prompt: \"noise\"\n"
        "0.03.381.020 I srv  update_slots: all slots are idle\n")
    with pytest.raises(runtime.ServerError) as exc_info:
        runtime.verify_offload(tmp_path, "gpu", "vulkan")
    assert "Vulkan 设备" in str(exc_info.value)


def test_verify_offload_rejects_zero_layer_fallback(tmp_path, monkeypatch):
    """设备行在但 offloaded 0/N → 判负立即生效（不静默回退 CPU），不做无意义等待。"""
    monkeypatch.setattr(runtime, "VERIFY_EVIDENCE_RESCAN_S", 30.0)
    _write_llama_log(
        tmp_path,
        "0.00.446.464 I llama_prepare_model_devices: using device Vulkan0 "
        "(AMD Radeon RX 580 2048SP (RADV POLARIS10)) (0000:01:00.0) - 15577 MiB free\n"
        "0.00.671.250 I load_tensors: offloaded 0/33 layers to GPU\n")
    with pytest.raises(runtime.ServerError) as exc_info:
        runtime.verify_offload(
            tmp_path, "gpu", "vulkan",
            expect_gpu_name="AMD Radeon RX 580 2048SP (RADV POLARIS10)")
    assert "offloaded 0" in str(exc_info.value)


def test_verify_offload_waits_for_async_drained_evidence(tmp_path, monkeypatch):
    """stdout 管道异步过滤落盘：证据行晚于首次扫描才刷入文件时，verify 在
    有界重扫窗口内拿到证据，而不是立即误判失败。"""
    monkeypatch.setattr(runtime, "VERIFY_EVIDENCE_RESCAN_S", 5.0)
    monkeypatch.setattr(runtime, "VERIFY_EVIDENCE_POLL_S", 0.05)
    lp = _write_llama_log(
        tmp_path, "0.01.999.133 I srv  server_on_li: listening on http://127.0.0.1:8724\n")

    def late_flush():
        time.sleep(0.3)
        with open(lp, "a", encoding="utf-8") as f:
            f.write("0.00.446.464 I llama_prepare_model_devices: using device Vulkan0 "
                    "(AMD Radeon RX 580 2048SP (RADV POLARIS10)) (0000:01:00.0) - 15577 MiB free\n")
            f.write("0.00.671.250 I load_tensors: offloaded 16/33 layers to GPU\n")

    writer = threading.Thread(target=late_flush, daemon=True)
    writer.start()
    gpu, ratio = runtime.verify_offload(
        tmp_path, "gpu", "vulkan",
        expect_gpu_name="AMD Radeon RX 580 2048SP (RADV POLARIS10)")
    writer.join(timeout=5)
    assert gpu == "AMD Radeon RX 580 2048SP (RADV POLARIS10)"
    assert ratio == "16/33"


def test_start_record_uses_v2_identity_fields(tmp_path, monkeypatch):
    """start() 写入的 pid.json 含 owned/启动时间/命令行/端口/image_path（v2 身份）；
    stdout 接过滤排水管道（POSIX 子进程带 SIGPIPE 忽略），排水线程读到 EOF 即收尾。"""
    captured = {}

    class FakeProc:
        pid = 5678
        returncode = None
        stdout = io.BytesIO(b"")

        def poll(self):
            return None

    def fake_popen(args, **kw):
        captured["args"] = args
        captured["kw"] = kw
        return FakeProc()

    monkeypatch.setattr(runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runtime, "_pid_image_path", lambda pid: "C:/fake/llama-server.exe")
    monkeypatch.setattr(runtime, "_pid_start_id", lambda pid: "win:987654321")
    proc = runtime.start(tmp_path, r"C:\fake\llama-server.exe", "model.gguf",
                         "127.0.0.1", 18726, ctx=4096, parallel=1,
                         kind="vulkan", ngl=16, device=None)
    assert proc.pid == 5678
    # stdout 接线：管道 + 合并 stderr，交给过滤排水线程（绝不直接整文件落盘）
    assert captured["kw"]["stdout"] == subprocess.PIPE
    assert captured["kw"]["stderr"] == subprocess.STDOUT
    if not runtime.IS_WINDOWS:
        assert captured["kw"]["restore_signals"] is False
        assert "preexec_fn" not in captured["kw"]
    for t in threading.enumerate():
        if t.name.startswith("llama-log-drain-"):
            t.join(timeout=5)
            assert not t.is_alive(), "排水线程未在读到 EOF 后退出"
    rec = store.load_pid(tmp_path)
    assert rec["owned"] is True
    assert rec["pid"] == 5678
    assert rec["process_start_id"] == "win:987654321"
    assert rec["image_path"] == "C:/fake/llama-server.exe"
    assert rec["port"] == 18726
    assert "--alias" in rec["cmdline"] and "--port" in rec["cmdline"]
    assert rec["api_base"] == "http://127.0.0.1:18726/v1"
    assert rec["started"] and rec["started_at"]
    # Windows: 启动带 BREAKAWAY 尝试（防父级 Job 连带杀）
    if os.name == "nt":
        flags = captured["kw"]["creationflags"]
        assert flags & getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)


def test_legacy_pid_record_still_recognized(tmp_path, sleeper, monkeypatch):
    """向后兼容：阶段4 之前的旧版 pid.json（无 owned/start_id）按 server_path
    子串匹配识别（原有语义），不影响既有部署。"""
    legacy = {
        "pid": sleeper.pid,
        "server_path": r"C:\fake\path\llama-server.exe",
        "api_base": "http://127.0.0.1:18724/v1",
        "host": "127.0.0.1", "port": 18724,
        "started": "2026-12-01 07:50:09",
    }
    store.save_pid(tmp_path, legacy)
    rec = store.load_pid(tmp_path)
    # 子进程 cmdline 含该 marker → 识别为我们的（旧语义保留）
    ours, why = runtime._is_ours(rec)
    assert ours is True, why


def test_stop_managed_none_when_no_record(tmp_path):
    assert runtime.stop_managed(tmp_path) == "none"


# ---------------------------------------------------------------------------
# 8. 即时持久化（硬重启恢复）、断管防丢进度、启动清理、有限重启上限、共享服务复用
# ---------------------------------------------------------------------------


def test_epub_persists_every_segment_immediately_for_hard_reboot_recovery(tmp_path):
    """每段翻译完成即原子落盘（不必等到第 20 段），模拟第 4 段突发系统硬重启：
    磁盘上已落盘前 3 段，重启后从第 4 段续译。"""
    from book_maker.checkpoint import inspect_checkpoint

    paras = [f"段落{i}：用于验证即时持久化与系统重启恢复的独立正文句子。" for i in range(1, 8)]
    src = tmp_path / "book.epub"
    _build_epub(src, paras)

    observed_disk_counts: list[int] = []

    class ObserveDiskModel(_RecordingModel):
        def translate(self, text, *args, **kwargs):
            bin_path = tmp_path / ".book.epub.progress.bin"
            if bin_path.is_file():
                observed_disk_counts.append(inspect_checkpoint(bin_path)["count"])
            else:
                observed_disk_counts.append(0)
            if len(self.calls) == 3:
                # 模拟硬断电/系统重启（BaseException 绕过 except Exception，验证落盘已提前发生）
                raise BaseException("simulated hard reboot after paragraph 3")
            return super().translate(text, *args, **kwargs)

    loader = EPUBBookLoader(str(src), ObserveDiskModel, "k", False,
                            "simplified chinese", max_segment_chars=320)
    with pytest.raises(BaseException, match="simulated hard reboot"):
        loader.make_bilingual_book()

    # 进入第 4 段翻译前，磁盘检查点就已经有 0, 1, 2, 3 段（未依赖 except 块保存！）
    assert observed_disk_counts == [0, 1, 2, 3]
    assert inspect_checkpoint(tmp_path / ".book.epub.progress.bin")["count"] == 3


def test_broken_stdout_pipe_still_saves_checkpoint_on_exception(tmp_path, monkeypatch):
    """stdout 管道已断（BrokenPipeError）时，异常路径仍先落盘检查点再忽略打印错误。"""
    import book_maker.loader.epub_loader as epub_mod
    from book_maker.checkpoint import inspect_checkpoint

    paras = [f"第{i}段正文内容用于验证断管保存。" for i in range(1, 6)]
    src = tmp_path / "book.epub"
    _build_epub(src, paras)

    class FailOn4(_RecordingModel):
        def translate(self, text, *args, **kwargs):
            if len(self.calls) == 3:
                # 模拟父进程 WebUI 崩溃导致 stdout 管道断裂，同时翻译侧报错
                def broken_print(*a, **kw):
                    raise BrokenPipeError("broken stdout pipe")
                monkeypatch.setattr(epub_mod, "print", broken_print)
                raise ServiceUnavailableError("llama-server crashed")
            return super().translate(text, *args, **kwargs)

    loader = EPUBBookLoader(str(src), FailOn4, "k", False,
                            "simplified chinese", max_segment_chars=320)
    with pytest.raises(SystemExit) as exc_info:
        loader.make_bilingual_book()
    assert exc_info.value.code == 1
    assert inspect_checkpoint(tmp_path / ".book.epub.progress.bin")["count"] == 3


def test_start_and_verify_cleans_up_on_ctrl_c_and_bounds_port_retries(tmp_path, monkeypatch):
    """加载期 Ctrl+C 必须清理自启动进程不留孤儿；端口冲突重试受 MAX_START_ATTEMPTS 上限约束。"""
    import webui.local_llm as llm

    stops: list[Path] = []
    starts: list[int] = []

    class DummyProc:
        pid = 7777

        def poll(self):
            return None

    monkeypatch.setattr(runtime, "start", lambda root, sp, mp, host, port, **kw: (starts.append(port), DummyProc())[1])
    monkeypatch.setattr(runtime, "stop_managed", lambda root: (stops.append(Path(root)), "stopped")[1])

    # 场景①：wait_health 期间收到 KeyboardInterrupt → 立即清理我们拉起的进程
    def interrupt_wait(*a, **kw):
        raise KeyboardInterrupt()

    monkeypatch.setattr(runtime, "wait_health", interrupt_wait)
    with pytest.raises(KeyboardInterrupt):
        llm._start_and_verify(tmp_path, "cpu", "cpu", "srv", "m.gguf", 18730, 0, 4096, None)
    assert len(starts) == 1
    assert len(stops) == 1

    # 场景②：端口绑定冲突 → 最多重试 MAX_START_ATTEMPTS 次，绝不无限重启
    starts.clear()
    stops.clear()
    monkeypatch.setattr(runtime, "MAX_START_ATTEMPTS", 3)
    monkeypatch.setattr(runtime, "pick_port", lambda host, pref=None: 19000 + len(starts))
    monkeypatch.setattr(runtime, "log_tail", lambda root, n=20: "failed to bind address already in use")

    def fail_bind(*a, **kw):
        raise runtime.ServerError("llama-server 启动后提前退出")

    monkeypatch.setattr(runtime, "wait_health", fail_bind)
    with pytest.raises(runtime.ServerError):
        llm._start_and_verify(tmp_path, "cpu", "cpu", "srv", "m.gguf", 18731, 0, 4096, None)
    assert len(starts) == 3  # 严格等于有限上限
    assert len(stops) == 3


def test_reuse_connects_to_external_shared_server_without_killing(tmp_path, monkeypatch):
    """首选端口上已有用户手动启动的兼容 llama-server：reuse 直接连接复用，
    不调用 stop_managed 也不写 pid.json 冒领所有权。"""
    import webui.local_llm as llm

    srv = _StubLLMServer(phases=("ready",))
    try:
        monkeypatch.setattr(llm.fetch, "ensure_llama_runtime", lambda root, kind: Path("srv"))
        monkeypatch.setattr(llm.fetch, "ensure_model", lambda root: Path("m.gguf"))
        stop_called: list[bool] = []
        start_called: list[bool] = []
        monkeypatch.setattr(runtime, "stop_managed", lambda root: (stop_called.append(True), "none")[1])
        monkeypatch.setattr(runtime, "start", lambda *a, **kw: start_called.append(True))

        cfg = {
            "enabled": True, "mode": "cpu", "device_label": "CPU",
            "api_base": srv.api_base,
            "runtime": {"kind": "cpu"},
            "server": {"port": srv.port, "ctx": 4096, "ngl": 0},
        }
        llm.reuse(tmp_path, cfg)
        assert stop_called == []
        assert start_called == []
        assert not store.pid_path(tmp_path).exists()
    finally:
        srv.close()


def test_recover_stale_runs_and_pid_cleared_after_finish(webui_env, monkeypatch):
    """启动清扫回收遗留 running 记录并删除含明文密钥的 task_config.json；
    任务结束后 TASK.pid/proc 归 None。"""
    # 1. 预置遗留 running 记录与 task_config.json
    server.save_runs_index([
        {"run_id": "r-stale", "status": "running", "book_name": "book.epub"},
        {"run_id": "r-done", "status": "completed", "book_name": "book.epub"},
    ])
    cfg_file = server.RUNS_DIR / "task_config.json"
    cfg_file.write_text(json.dumps({"api_key": "sk-secret-stale"}), encoding="utf-8")

    summary = server.recover_stale_runs()
    assert summary == {"reconciled": 1, "config_removed": True}
    assert not cfg_file.exists()
    rows = {r["run_id"]: r for r in server.load_runs_index()}
    assert rows["r-stale"]["status"] == "failed" and rows["r-stale"]["cause"] == "crash"
    assert rows["r-done"]["status"] == "completed"

    # 2. 任务结束后 pid/proc 归 None
    class QuickProc:
        pid = 8899
        stdout = types.SimpleNamespace(readline=lambda: "", close=lambda: None)

        def poll(self):
            return 0

        def wait(self):
            return 0

    tm = server.TaskManager()
    monkeypatch.setattr(server, "TASK", tm)
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: QuickProc())

    async def scenario():
        await tm.start({"book": "book.epub", "model_source": "cloud",
                        "api_key": "sk-test-0123456789", "api_base": "http://127.0.0.1:9/v1"},
                       resume=False)
        await asyncio.wait_for(tm._reader_task, timeout=5)

    asyncio.run(scenario())
    assert tm.pid is None and tm.proc is None
    assert tm.status()["pid"] is None


def test_non_ascii_windows_path_cmdline_ownership_and_stop(tmp_path):
    """复审缺陷回归：含中文/日文等非 ASCII 路径的自有进程，Windows PowerShell
    显式 UTF-8 输出后能完整解码，_is_ours 识别为自有，stop_managed 正常停止并清记录。"""
    marker = r"C:\测试中文路径\日本語\llama-server.exe"
    s = _Sleeper(marker=marker, port=18999)
    try:
        raw = runtime._pid_cmdline(s.pid)
        assert marker in raw, f"非 ASCII 路径解码失败或乱码：{raw!r}"
        assert "\ufffd" not in raw
        rec = {
            "pid": s.pid,
            "server_path": marker,
            "image_path": runtime._pid_image_path(s.pid),
            "process_start_id": runtime._pid_start_id(s.pid),
            "cmdline": [marker, "--port", "18999", "--alias", "hymt2-local"],
            "port": 18999,
            "owned": True,
        }
        store.save_pid(tmp_path, rec)
        ours, why = runtime._is_ours(rec)
        assert ours is True, why
        result = runtime.stop_managed(tmp_path)
        assert result == "stopped"
        assert not s.alive()
        assert not store.pid_path(tmp_path).exists()
    finally:
        s.kill()


def test_decode_windows_output_utf8_and_cp936_fallback(monkeypatch):
    """_decode_windows_output：优先严格 UTF-8（去 BOM），退回本地 OEM/GBK 代码页，
    完全非法字节返回空串（绝不产出 U+FFFD 乱码）。"""
    sample = r"C:\测试中文路径\llama-server.exe --port 18724"
    assert runtime._decode_windows_output(sample.encode("utf-8")) == sample
    assert runtime._decode_windows_output(b"\xef\xbb\xbf" + sample.encode("utf-8")) == sample
    # 模拟未切 UTF-8 的旧 PowerShell 输出 cp936 字节
    monkeypatch.setattr(runtime.locale, "getpreferredencoding", lambda do_setlocale=False: "cp936")
    assert runtime._decode_windows_output(sample.encode("cp936")) == sample
    # 完全不可解码的字节（关闭 mbcs 回退）→ 空串而非 U+FFFD
    monkeypatch.setattr(runtime, "IS_WINDOWS", False)
    monkeypatch.setattr(runtime.locale, "getpreferredencoding", lambda do_setlocale=False: "utf-8")
    assert runtime._decode_windows_output(b"\xff\xfe\x80\x81") == ""


def test_mojibake_or_unreadable_cmdline_is_unverified_not_foreign(tmp_path, sleeper, monkeypatch):
    """命令行含 U+FFFD 乱码（解码损失）或 PowerShell 非零退出时，归为 unverified
    并保留 pid.json，绝不误判为 foreign 并毁掉记录或误杀进程。"""
    marker = r"C:\测试中文路径\llama-server.exe"
    rec = {
        "pid": sleeper.pid,
        "server_path": marker,
        "image_path": runtime._pid_image_path(sleeper.pid),
        "process_start_id": runtime._pid_start_id(sleeper.pid),
        "cmdline": [marker, "--port", "18724"],
        "port": 18724,
        "owned": True,
    }
    store.save_pid(tmp_path, rec)
    # 场景①：命令行出现 U+FFFD 替换字符导致非 ASCII 路径匹配失败
    monkeypatch.setattr(
        runtime, "_pid_cmdline",
        lambda pid, timeout=5: "python.exe C:\\\ufffd\ufffd\ufffd\ufffd\\llama-server.exe --port=18724",
    )
    ours, why = runtime._is_ours(rec)
    assert ours is False and "无法可靠解码" in why
    assert runtime.stop_managed(tmp_path) == "unverified"
    assert sleeper.alive()
    assert store.pid_path(tmp_path).exists()  # 记录必须保留

    # 场景②：强杀升级前二次复验若命令行暂不可读 → 返回 unverified 且不强杀不删记录
    call_count = {"n": 0}

    def flaky_is_ours(r):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return True, f"PID {sleeper.pid}"
        return False, "无法读取进程命令行（宁可不管理，也不误杀）"

    monkeypatch.setattr(runtime, "_is_ours", flaky_is_ours)
    monkeypatch.setattr(runtime.subprocess, "run", lambda *a, **kw: types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(runtime.time, "sleep", lambda s: None)
    assert runtime.stop_managed(tmp_path) == "unverified"
    assert sleeper.alive()
    assert store.pid_path(tmp_path).exists()


