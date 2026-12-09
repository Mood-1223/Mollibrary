"""统一网络代理策略与 Tailscale 兼容测试（含真实本地模拟 HTTP 代理服务器路径验证）。

覆盖要点：
1. 四类目标分类（A 本地回环 / B Tailscale / C 云端 API / D 模型下载）；
2. 真实请求路径（内建本地 HTTP 代理 + IPv4/IPv6 目标服务器）：
   - Clash 场景模拟（设全套 HTTP/HTTPS/ALL 代理、无 NO_PROXY）下 127.0.0.1、localhost、::1 全部直连；
   - 云端目标与模型下载（httpx / requests / urllib / CustomAPI / fetch）真实走代理；
   - 已配置 Tailscale IP / MagicDNS / CIDR 直连（不走代理），关闭开关后可恢复走代理；
   - 未配置/未安装 Tailscale 一切正常；
   - 用户自定义 NO_PROXY 不被覆盖，大小写环境变量全兼容；
   - 完全没有代理环境变量时一切正常；
3. 审计修复点验证：CustomAPI、GroqClient、liteLLM、CLI --proxy、WebUI 子进程 env、
   0.0.0.0 监听安全警告、代理凭据脱敏。
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from book_maker import network_policy as np
from book_maker.network_policy import (
    TargetCategory,
    build_requests_session,
    build_subprocess_env,
    build_urllib_opener,
    classify_bind_host,
    classify_target,
    clear_tailscale_cli_cache,
    describe_bind_security,
    detect_tailscale_info,
    get_http_client_config,
    merge_no_proxy,
    resolve_proxy,
    safe_httpx_kwargs,
    should_bypass_proxy,
    sync_proxy_env,
    validate_network_config,
)


ALL_NET_ENV_KEYS = (
    "http_proxy",
    "HTTP_PROXY",
    "https_proxy",
    "HTTPS_PROXY",
    "all_proxy",
    "ALL_PROXY",
    "no_proxy",
    "NO_PROXY",
    "BBM_TAILSCALE_BYPASS",
    "BBM_TAILSCALE_HOSTS",
    "BBM_TAILSCALE_DOMAINS",
    "BBM_TAILSCALE_CIDRS",
    "BBM_TAILSCALE_CLI_PROBE",
    "BBM_HF_MIRROR",
    "BBM_GH_PROXY",
)


@pytest.fixture(autouse=True)
def clean_network_env(monkeypatch):
    """每个用例前清空代理与 Tailscale 环境变量及 CLI 探测缓存。"""
    for key in ALL_NET_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    clear_tailscale_cli_cache()
    yield
    clear_tailscale_cli_cache()


# ---------------------------------------------------------------------------
# 本地模拟 HTTP 代理服务器与本地 IPv4 / IPv6 目标服务器
# ---------------------------------------------------------------------------


class _MockProxyServer:
    """线程化本地 HTTP 代理服务器：记录每一条经由代理发出的请求。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return  # 静默测试输出

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                with owner._lock:
                    owner.requests.append(
                        {
                            "method": method,
                            "path": self.path,
                            "host": self.headers.get("Host", ""),
                            "body": raw_body.decode("utf-8", errors="replace"),
                        }
                    )

                # 模拟下载文件请求（fetch.py 测试）
                if self.path.endswith("/mock-model.bin"):
                    payload = b"PROXIED-MODEL-BINARY-PAYLOAD"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                # 模拟代理劫持回环时返回 502（真实 Clash 场景常报错）
                if any(h in self.path for h in ("127.0.0.1", "localhost", "[::1]")):
                    err = json.dumps({"error": "proxy_hijacked_loopback"}).encode("utf-8")
                    self.send_response(502)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return

                resp_obj = {
                    "via": "mock_proxy",
                    "method": method,
                    "path": self.path,
                    "data": "proxied_translation",
                }
                payload = json.dumps(resp_obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host, self.port = self._httpd.server_address
        self.url = f"http://{self.host}:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def clear(self) -> None:
        with self._lock:
            self.requests.clear()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _MockTargetServer:
    """线程化本地直连目标服务器（支持 IPv4 127.0.0.1 与 IPv6 ::1）。"""

    def __init__(self, bind_host: str, label: str) -> None:
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                with owner._lock:
                    owner.requests.append({"method": method, "path": self.path})

                if self.path.endswith("/direct-model.bin"):
                    payload = b"DIRECT-LOCAL-MIRROR-PAYLOAD"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                resp_obj = {
                    "via": label,
                    "method": method,
                    "path": self.path,
                    "data": f"direct_{label}",
                }
                payload = json.dumps(resp_obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        if ":" in bind_host:
            class IPv6HTTPServer(http.server.ThreadingHTTPServer):
                address_family = socket.AF_INET6

            self._httpd = IPv6HTTPServer((bind_host, 0), Handler)
            self.host, self.port = self._httpd.server_address[:2]
            self.base_url = f"http://[{self.host}]:{self.port}"
        else:
            self._httpd = http.server.ThreadingHTTPServer((bind_host, 0), Handler)
            self.host, self.port = self._httpd.server_address[:2]
            self.base_url = f"http://{self.host}:{self.port}"

        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def clear(self) -> None:
        with self._lock:
            self.requests.clear()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture(scope="module")
def mock_proxy():
    srv = _MockProxyServer()
    yield srv
    srv.close()


@pytest.fixture(scope="module")
def target_v4():
    srv = _MockTargetServer("127.0.0.1", "direct_v4")
    yield srv
    srv.close()


@pytest.fixture(scope="module")
def target_v6():
    try:
        srv = _MockTargetServer("::1", "direct_v6")
    except OSError:
        pytest.skip("当前环境未启用 IPv6 回环 ::1")
    yield srv
    srv.close()


@pytest.fixture(autouse=True)
def reset_mock_servers(mock_proxy, target_v4):
    mock_proxy.clear()
    target_v4.clear()


# ---------------------------------------------------------------------------
# 1. 四类目标分类测试（A 回环 / B Tailscale / C 云端 / D 模型下载）
# ---------------------------------------------------------------------------


def test_classify_four_target_categories(monkeypatch):
    # A. 本地回环
    for addr in (
        "http://127.0.0.1:8724/v1",
        "http://127.0.1.5:8080/v1",
        "http://localhost:11434/v1",
        "http://api.localhost:8080/v1",
        "http://[::1]:8724/v1",
        "::1",
    ):
        assert classify_target(addr) == TargetCategory.LOCAL_LOOPBACK
        assert should_bypass_proxy(addr) is True

    # B. Tailscale（默认网段 + MagicDNS）
    for addr in (
        "http://100.64.0.1:8724/v1",
        "http://100.100.100.100:8080/v1",
        "http://100.127.255.254:8080/v1",
        "http://[fd7a:115c:a1e0::1]:8724/v1",
        "http://gpu-box.tail1234.ts.net:8724/v1",
    ):
        assert classify_target(addr) == TargetCategory.TAILSCALE
        assert should_bypass_proxy(addr) is True

    # 边界外 IP 不误判为 Tailscale
    assert classify_target("http://100.63.255.255/v1") == TargetCategory.CLOUD_API
    assert classify_target("http://100.128.0.1/v1") == TargetCategory.CLOUD_API

    # C. 云端 API
    for addr in (
        "https://api.openai.com/v1",
        "https://api.anthropic.com",
        "https://api.deepseek.com/v1",
        "https://api.x.ai/v1",
    ):
        assert classify_target(addr) == TargetCategory.CLOUD_API
        assert should_bypass_proxy(addr) is False

    # D. 模型下载
    for addr in (
        "https://huggingface.co/owner/repo/resolve/main/model.gguf",
        "https://hf-mirror.com/owner/repo/model.gguf",
        "https://github.com/ggml-org/llama.cpp/releases/download/b1/llama.zip",
    ):
        assert classify_target(addr) == TargetCategory.MODEL_DOWNLOAD
        assert should_bypass_proxy(addr) is False

    # 镜像优先级：外部镜像为 MODEL_DOWNLOAD，本机/Tailscale 镜像仍按 A/B 优先直连
    monkeypatch.setenv("BBM_HF_MIRROR", "https://mirror.example.org")
    assert classify_target("https://mirror.example.org/model.gguf") == TargetCategory.MODEL_DOWNLOAD
    monkeypatch.setenv("BBM_HF_MIRROR", "http://127.0.0.1:9000")
    assert classify_target("http://127.0.0.1:9000/model.gguf") == TargetCategory.LOCAL_LOOPBACK
    monkeypatch.setenv("BBM_HF_MIRROR", "http://100.64.2.3:9000")
    assert classify_target("http://100.64.2.3:9000/model.gguf") == TargetCategory.TAILSCALE


# ---------------------------------------------------------------------------
# 2. 真实请求路径：Clash 代理场景下回环直连（127.0.0.1 / localhost / ::1）
# ---------------------------------------------------------------------------


def test_real_loopback_127_bypasses_clash_proxy(monkeypatch, mock_proxy, target_v4):
    """Clash 场景模拟：全量设置 HTTP/HTTPS/ALL 代理且无 NO_PROXY，127.0.0.1 必须全部直连。"""
    monkeypatch.setenv("http_proxy", mock_proxy.url)
    monkeypatch.setenv("https_proxy", mock_proxy.url)
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("HTTPS_PROXY", mock_proxy.url)
    monkeypatch.setenv("ALL_PROXY", mock_proxy.url)

    url = f"{target_v4.base_url}/v1/models"

    # httpx 客户端
    kw, warnings = safe_httpx_kwargs(timeout=5, api_base=url)
    assert warnings == []
    with httpx.Client(**kw) as client:
        resp = client.get(url)
    assert resp.status_code == 200
    assert resp.json()["via"] == "direct_v4"

    # requests 客户端
    session, warnings = build_requests_session(target=url)
    assert warnings == []
    with session:
        resp2 = session.get(url, timeout=5)
    assert resp2.status_code == 200
    assert resp2.json()["via"] == "direct_v4"

    # urllib 客户端
    opener, warnings = build_urllib_opener(target=url)
    assert warnings == []
    with opener.open(url, timeout=5) as r:
        data = json.loads(r.read().decode("utf-8"))
    assert data["via"] == "direct_v4"

    # 代理服务器一滴回环流量都没收到
    assert mock_proxy.requests == []
    assert len(target_v4.requests) == 3


def test_real_localhost_bypasses_proxy(monkeypatch, mock_proxy, target_v4):
    """localhost 真实请求在全局代理下直连，不经模拟代理服务器。"""
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("http_proxy", mock_proxy.url)

    url = f"http://localhost:{target_v4.port}/health"

    kw, _ = safe_httpx_kwargs(timeout=5, api_base=url)
    with httpx.Client(**kw) as client:
        r1 = client.get(url)
    assert r1.status_code == 200 and r1.json()["via"] == "direct_v4"

    session, _ = build_requests_session(target=url)
    with session:
        r2 = session.get(url, timeout=5)
    assert r2.status_code == 200 and r2.json()["via"] == "direct_v4"

    opener, _ = build_urllib_opener(target=url)
    with opener.open(url, timeout=5) as r3:
        assert json.loads(r3.read().decode("utf-8"))["via"] == "direct_v4"

    assert mock_proxy.requests == []


def test_real_ipv6_loopback_bypasses_proxy(monkeypatch, mock_proxy, target_v6):
    """::1 真实请求在全局代理（含裸 IPv6 NO_PROXY）下直连，且不触发 InvalidURL。"""
    target_v6.clear()
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("ALL_PROXY", mock_proxy.url)
    monkeypatch.setenv("NO_PROXY", "::1,localhost")

    url = f"{target_v6.base_url}/v1/models"

    kw, warnings = safe_httpx_kwargs(timeout=5, api_base=url)
    assert warnings == []
    with httpx.Client(**kw) as client:
        r1 = client.get(url)
    assert r1.status_code == 200 and r1.json()["via"] == "direct_v6"

    session, warnings = build_requests_session(target=url)
    assert warnings == []
    with session:
        r2 = session.get(url, timeout=5)
    assert r2.status_code == 200 and r2.json()["via"] == "direct_v6"

    opener, warnings = build_urllib_opener(target=url)
    assert warnings == []
    with opener.open(url, timeout=5) as r3:
        assert json.loads(r3.read().decode("utf-8"))["via"] == "direct_v6"

    assert mock_proxy.requests == []
    assert len(target_v6.requests) == 3


def test_real_custom_api_translator_loopback_vs_cloud(monkeypatch, mock_proxy, target_v4):
    """审计修复验证：CustomAPI 指向本机时直连，指向云端时走代理。"""
    from book_maker.translator.custom_api_translator import CustomAPI

    monkeypatch.setattr(time, "sleep", lambda *_: None)
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("http_proxy", mock_proxy.url)

    # 1. 本机 CustomAPI：直连
    local_tr = CustomAPI(f"{target_v4.base_url}/translate", "simplified chinese")
    assert local_tr.translate("hello") == "direct_direct_v4"
    assert mock_proxy.requests == []
    assert len(target_v4.requests) == 1

    # 2. 云端 CustomAPI：真实走代理
    cloud_tr = CustomAPI("http://cloud-translate.example.invalid/translate", "simplified chinese")
    assert cloud_tr.translate("hello") == "proxied_translation"
    assert len(mock_proxy.requests) == 1
    assert "cloud-translate.example.invalid" in mock_proxy.requests[0]["path"]


# ---------------------------------------------------------------------------
# 3. 真实请求路径：云端 API 与模型下载保留用户代理 + 大小写环境变量兼容
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("env_key", ["http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"])
def test_real_cloud_api_uses_proxy_case_insensitive(monkeypatch, mock_proxy, env_key):
    """无论代理环境变量是大写还是小写，云端 API 请求都真实经由模拟代理服务器发出。"""
    monkeypatch.setenv(env_key, mock_proxy.url)
    cloud_url = "http://cloud-api.example.invalid/v1/chat/completions"

    # httpx
    kw, warnings = safe_httpx_kwargs(timeout=5, api_base=cloud_url)
    assert warnings == []
    with httpx.Client(**kw) as client:
        r1 = client.get(cloud_url)
    assert r1.status_code == 200 and r1.json()["via"] == "mock_proxy"

    # requests
    session, warnings = build_requests_session(target=cloud_url)
    assert warnings == []
    with session:
        r2 = session.get(cloud_url, timeout=5)
    assert r2.status_code == 200 and r2.json()["via"] == "mock_proxy"

    # urllib
    opener, warnings = build_urllib_opener(target=cloud_url)
    assert warnings == []
    with opener.open(cloud_url, timeout=5) as r3:
        assert json.loads(r3.read().decode("utf-8"))["via"] == "mock_proxy"

    assert len(mock_proxy.requests) == 3
    assert all("cloud-api.example.invalid" in req["path"] for req in mock_proxy.requests)


def test_real_model_download_fetch_uses_proxy_and_local_mirror_direct(
    monkeypatch, mock_proxy, target_v4, tmp_path: Path
):
    """D 类模型下载：HuggingFace 云端走代理；本机镜像直连。"""
    from webui.local_llm import fetch

    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)

    # 1. 云端 HF 下载 -> 真实经由 mock_proxy
    cloud_payload = b"PROXIED-MODEL-BINARY-PAYLOAD"
    cloud_sha = hashlib.sha256(cloud_payload).hexdigest()
    cloud_part = tmp_path / "cloud.bin.part"
    got_sha = fetch._download_once(
        "http://huggingface.co/owner/repo/mock-model.bin",
        cloud_part,
        cloud_sha,
        len(cloud_payload),
        "test-cloud",
    )
    assert got_sha == cloud_sha
    assert cloud_part.read_bytes() == cloud_payload
    assert len(mock_proxy.requests) == 1
    assert "huggingface.co" in mock_proxy.requests[0]["path"]

    # 2. 本机回环镜像下载 -> 直连 target_v4，绝不走代理
    mock_proxy.clear()
    direct_payload = b"DIRECT-LOCAL-MIRROR-PAYLOAD"
    direct_sha = hashlib.sha256(direct_payload).hexdigest()
    direct_part = tmp_path / "direct.bin.part"
    got_sha2 = fetch._download_once(
        f"{target_v4.base_url}/direct-model.bin",
        direct_part,
        direct_sha,
        len(direct_payload),
        "test-direct",
    )
    assert got_sha2 == direct_sha
    assert direct_part.read_bytes() == direct_payload
    assert mock_proxy.requests == []


# ---------------------------------------------------------------------------
# 4. Tailscale IP / MagicDNS 直连、可配置/可关闭、未安装/未配置完全正常
# ---------------------------------------------------------------------------


def test_tailscale_ip_and_magicdns_bypass_proxy_and_can_disable(monkeypatch, mock_proxy):
    """已配置/默认 Tailscale IP 与 MagicDNS 默认直连（不走代理），关闭开关后重新走代理。"""
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("BBM_TAILSCALE_HOSTS", "my-gpu-box,100.88.1.2")
    monkeypatch.setenv("BBM_TAILSCALE_DOMAINS", ".tail-custom.internal")

    ts_targets = [
        "http://100.64.10.20:8724/v1/models",
        "http://[fd7a:115c:a1e0::10]:8724/v1/models",
        "http://gpu-node.tail1234.ts.net:8724/v1/models",
        "http://my-gpu-box:8724/v1/models",
        "http://worker.tail-custom.internal:8724/v1/models",
    ]
    for target in ts_targets:
        assert classify_target(target) == TargetCategory.TAILSCALE
        assert should_bypass_proxy(target) is True
        proxy_url, warnings = resolve_proxy(target)
        assert proxy_url is None and warnings == []

        httpx_kw, _ = safe_httpx_kwargs(timeout=2, api_base=target)
        assert httpx_kw == {"trust_env": False, "timeout": 2}

        req_cfg, _ = get_http_client_config("requests", target=target)
        assert req_cfg["trust_env"] is False
        assert req_cfg["proxies"] == {"http": None, "https": None}

    # 真实请求验证：对 MagicDNS 主机在开启 Tailscale 直连时绝不会发送到 mock_proxy
    magic_url = "http://unreachable-node.tail1234.ts.net/v1/models"
    kw, _ = safe_httpx_kwargs(timeout=0.5, api_base=magic_url)
    with pytest.raises(httpx.HTTPError):
        with httpx.Client(**kw) as client:
            client.get(magic_url)
    assert mock_proxy.requests == [], "Tailscale MagicDNS 请求被错误发送到了代理服务器"

    # 关闭 Tailscale 自动直连后，真实请求走回用户代理 mock_proxy
    monkeypatch.setenv("BBM_TAILSCALE_BYPASS", "0")
    assert should_bypass_proxy(magic_url) is False
    kw_proxy, _ = safe_httpx_kwargs(timeout=5, api_base=magic_url)
    with httpx.Client(**kw_proxy) as client:
        resp = client.get(magic_url)
    assert resp.status_code == 200
    assert resp.json()["via"] == "mock_proxy"
    assert len(mock_proxy.requests) == 1
    assert "unreachable-node.tail1234.ts.net" in mock_proxy.requests[0]["path"]


def test_tailscale_not_installed_and_not_configured_works_normally(
    monkeypatch, mock_proxy, target_v4
):
    """未安装 tailscale CLI、未配置任何 BBM_TAILSCALE_* 变量时一切照常。"""
    monkeypatch.setattr(np.shutil, "which", lambda *_: None)
    info = detect_tailscale_info(use_cache=False)
    assert info == {"available": False, "ips": [], "domains": [], "hosts": []}

    # 即使显式开启 CLI 探测，未安装 tailscale 也绝不抛异常
    monkeypatch.setenv("BBM_TAILSCALE_CLI_PROBE", "1")
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)

    # 回环照常直连
    url_local = f"{target_v4.base_url}/health"
    kw_local, _ = safe_httpx_kwargs(timeout=5, api_base=url_local)
    with httpx.Client(**kw_local) as client:
        assert client.get(url_local).json()["via"] == "direct_v4"
    assert mock_proxy.requests == []

    # 云端照常走代理
    url_cloud = "http://cloud-normal.example.invalid/v1/models"
    kw_cloud, _ = safe_httpx_kwargs(timeout=5, api_base=url_cloud)
    with httpx.Client(**kw_cloud) as client:
        assert client.get(url_cloud).json()["via"] == "mock_proxy"
    assert len(mock_proxy.requests) == 1


def test_tailscale_cli_probe_optional_parsing(monkeypatch):
    """可选 Tailscale CLI 探测：能解析 MagicDNSSuffix / Self / Peer，失败时静默降级。"""
    fake_json = json.dumps(
        {
            "MagicDNSSuffix": "tail9999.ts.net",
            "Self": {
                "HostName": "my-laptop",
                "DNSName": "my-laptop.tail9999.ts.net.",
                "TailscaleIPs": ["100.77.1.1"],
            },
            "Peer": {
                "k1": {
                    "HostName": "linux-gpu",
                    "DNSName": "linux-gpu.tail9999.ts.net.",
                    "TailscaleIPs": ["100.77.1.2"],
                }
            },
        }
    ).encode("utf-8")

    class FakeProc:
        returncode = 0
        stdout = fake_json

    monkeypatch.setattr(np.shutil, "which", lambda name: "/usr/bin/tailscale" if name == "tailscale" else None)
    monkeypatch.setattr(np.subprocess, "run", lambda *a, **kw: FakeProc())
    monkeypatch.setenv("BBM_TAILSCALE_CLI_PROBE", "1")
    clear_tailscale_cli_cache()

    assert classify_target("http://linux-gpu:8724/v1") == TargetCategory.TAILSCALE
    assert should_bypass_proxy("http://linux-gpu:8724/v1") is True

    # 模拟 CLI 执行异常：必须安全降级不崩溃
    def boom(*a, **kw):
        raise RuntimeError("tailscale daemon down")

    monkeypatch.setattr(np.subprocess, "run", boom)
    clear_tailscale_cli_cache()
    info = detect_tailscale_info(use_cache=False)
    assert info["available"] is False


# ---------------------------------------------------------------------------
# 5. 用户自定义 NO_PROXY 不被覆盖 + 真实请求遵守 NO_PROXY（含 CIDR）
# ---------------------------------------------------------------------------


def test_user_no_proxy_preserved_and_respected_in_real_requests(monkeypatch, mock_proxy):
    """用户自定义 NO_PROXY 绝不被覆盖，且合并后同时保留用户条目、回环与 Tailscale 规则。"""
    # 1. POSIX 大小写共存场景（Windows 的 os.environ 键不区分大小写，用显式 dict 模拟 Linux/macOS）
    posix_env = {
        "HTTP_PROXY": mock_proxy.url,
        "NO_PROXY": "corp.internal,192.168.50.0/24",
        "no_proxy": "partner.local",
    }
    merged_posix = merge_no_proxy(env=posix_env)
    posix_entries = [e.strip() for e in merged_posix.split(",")]
    for expected in (
        "corp.internal",
        "192.168.50.0/24",
        "partner.local",
        "127.0.0.1",
        "localhost",
        "::1",
        "100.64.0.0/10",
        ".ts.net",
    ):
        assert expected in posix_entries

    sub_posix = build_subprocess_env(posix_env, api_base="http://127.0.0.1:8724/v1")
    assert sub_posix["HTTP_PROXY"] == mock_proxy.url
    assert "corp.internal" in sub_posix["NO_PROXY"]
    assert "partner.local" in sub_posix["no_proxy"]
    assert "127.0.0.1" in sub_posix["NO_PROXY"]
    assert sub_posix["NO_PROXY"] == sub_posix["no_proxy"]

    # 2. 真实 os.environ：用户自定义 NO_PROXY 不被覆盖，CIDR 与域名均生效
    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("NO_PROXY", "corp.internal,192.168.50.0/24,partner.local")

    sub_env = build_subprocess_env(api_base="http://127.0.0.1:8724/v1")
    assert sub_env["HTTP_PROXY"] == mock_proxy.url
    assert "corp.internal" in sub_env["NO_PROXY"]
    assert "192.168.50.0/24" in sub_env["NO_PROXY"]
    assert "partner.local" in sub_env["NO_PROXY"]
    assert "127.0.0.1" in sub_env["NO_PROXY"]

    assert should_bypass_proxy("http://api.corp.internal/v1") is True
    assert should_bypass_proxy("http://192.168.50.88:8000/v1") is True
    assert should_bypass_proxy("http://partner.local/v1") is True
    assert should_bypass_proxy("http://public-api.example.invalid/v1") is False

    # 3. 真实请求：命中用户 NO_PROXY 的域名绝不打给 mock_proxy，未命中的云端照常走代理
    bypass_url = "http://api.corp.internal/v1/models"
    kw_bypass, _ = safe_httpx_kwargs(timeout=0.5, api_base=bypass_url)
    with pytest.raises(httpx.HTTPError):
        with httpx.Client(**kw_bypass) as client:
            client.get(bypass_url)
    assert mock_proxy.requests == []

    cloud_url = "http://public-api.example.invalid/v1/models"
    kw_cloud, _ = safe_httpx_kwargs(timeout=5, api_base=cloud_url)
    with httpx.Client(**kw_cloud) as client:
        r = client.get(cloud_url)
    assert r.status_code == 200 and r.json()["via"] == "mock_proxy"
    assert len(mock_proxy.requests) == 1


def test_no_proxy_mount_pattern_bracketed_ipv6_with_port():
    """方括号 IPv6+端口 no_proxy 条目生成合法 mount pattern，httpx.Client 可构造。

    回归：``[::1]:8724`` 曾被整体二次包裹成 ``all://[[::1]:8724]``，
    ``httpx.Client(mounts=...)`` 在创建阶段即抛 ``InvalidURL``。
    """
    # 回归目标：带端口的方括号 IPv6 保持 [host]:port 形态
    assert np._no_proxy_mount_pattern("[::1]:8724") == "all://[::1]:8724"
    assert np._no_proxy_mount_pattern("[fd7a:115c:a1e0::1]:8080") == "all://[fd7a:115c:a1e0::1]:8080"

    # 既有三类形式行为保持
    assert np._no_proxy_mount_pattern("::1") == "all://[::1]"
    assert np._no_proxy_mount_pattern("[::1]") == "all://[::1]"
    assert np._no_proxy_mount_pattern("localhost:8724") == "all://localhost:8724"
    assert np._no_proxy_mount_pattern("localhost") == "all://localhost"
    assert np._no_proxy_mount_pattern("127.0.0.1") == "all://127.0.0.1"

    # 不合法方括号后缀返回 None，避免构造坏 mount
    assert np._no_proxy_mount_pattern("[::1") is None  # 未闭合
    assert np._no_proxy_mount_pattern("[::1]junk") is None  # ] 后跟非 :端口
    assert np._no_proxy_mount_pattern("[::1]:") is None  # 空端口
    assert np._no_proxy_mount_pattern("[]") is None  # 空括号
    assert np._no_proxy_mount_pattern("[[::1]:8724]") is None  # 嵌套括号

    # 任务原始复现形式：该 pattern 可直接构造 httpx.Client
    with httpx.Client(trust_env=False, mounts={"all://[::1]:8724": None}):
        pass

    # 完整链路：no_proxy 含方括号 IPv6+端口时，_env_proxy_map 与
    # get_http_client_config 生成合法 mounts 且无告警
    env = {
        "ALL_PROXY": "http://127.0.0.1:7890",
        "NO_PROXY": "[::1]:8724,::1,[::1],localhost:8724",
    }
    proxy_map = np._env_proxy_map(env)
    assert proxy_map["all://[::1]:8724"] is None
    assert proxy_map["all://[::1]"] is None
    assert proxy_map["all://localhost:8724"] is None

    kw, warnings = get_http_client_config("httpx", env=env)
    assert warnings == []
    assert kw["mounts"]["all://[::1]:8724"] is None
    with httpx.Client(**kw):
        pass


# ---------------------------------------------------------------------------
# 6. 完全没有代理环境变量时一切正常
# ---------------------------------------------------------------------------


def test_no_proxy_env_at_all_works_normally(target_v4):
    """完全没有任何代理与 Tailscale 环境变量时，所有客户端直连均正常工作、无告警。"""
    url = f"{target_v4.base_url}/v1/models"

    kw, w1 = safe_httpx_kwargs(timeout=5, api_base=url)
    assert w1 == []
    with httpx.Client(**kw) as client:
        assert client.get(url).json()["via"] == "direct_v4"

    session, w2 = build_requests_session(target=url)
    assert w2 == []
    with session:
        assert session.get(url, timeout=5).json()["via"] == "direct_v4"

    opener, w3 = build_urllib_opener(target=url)
    assert w3 == []
    with opener.open(url, timeout=5) as r:
        assert json.loads(r.read().decode("utf-8"))["via"] == "direct_v4"

    assert validate_network_config(host="127.0.0.1", port=8723) == []


# ---------------------------------------------------------------------------
# 7. CLI --proxy、Groq/liteLLM、监听安全警告与凭据脱敏
# ---------------------------------------------------------------------------


def test_sync_proxy_env_sets_both_cases_and_preserves_user_no_proxy():
    env = {"HTTP_PROXY": "http://old:1111", "NO_PROXY": "internal.corp"}
    sync_proxy_env("http://127.0.0.1:7890", environ=env)
    assert env["http_proxy"] == "http://127.0.0.1:7890"
    assert env["https_proxy"] == "http://127.0.0.1:7890"
    assert env["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert "internal.corp" in env["NO_PROXY"]
    assert "127.0.0.1" in env["NO_PROXY"]
    assert env["NO_PROXY"] == env["no_proxy"]


def test_groq_translator_uses_safe_httpx_client(monkeypatch):
    """GroqClient 在 socks:// + 裸 IPv6 NO_PROXY 环境下构造成功且对本机直连。"""
    from book_maker.translator import groq_translator

    captured: dict[str, Any] = {}

    class DummyCompletions:
        @staticmethod
        def create(**kw):
            return {"ok": True}

    class DummyChat:
        completions = DummyCompletions()

    class DummyGroq:
        chat = DummyChat()

        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setenv("ALL_PROXY", "socks://127.0.0.1:7890")
    monkeypatch.setenv("NO_PROXY", "localhost,::1")
    monkeypatch.setattr(groq_translator, "Groq", DummyGroq)

    client = groq_translator.GroqClient("sk-test", "simplified chinese")
    client.model = "llama3-8b-8192"
    client.create_chat_completion("hello")
    http_client = captured["http_client"]
    assert isinstance(http_client, httpx.Client)
    assert http_client.trust_env is False
    assert http_client._mounts  # 云端挂载了归一化后的代理

    # 指向本机时直连
    captured.clear()
    client_local = groq_translator.GroqClient("sk-test", "simplified chinese", api_base="http://127.0.0.1:8724/v1")
    client_local.model = "llama3-8b-8192"
    client_local.create_chat_completion("hello")
    assert not captured["http_client"]._mounts


def _install_fake_groq(monkeypatch, captured, *, init_error=None, request_error=None, completion=None):
    from book_maker.translator import groq_translator

    class DummyCompletions:
        @staticmethod
        def create(**kw):
            if request_error is not None:
                raise request_error
            return completion

    class DummyChat:
        completions = DummyCompletions()

    class DummyGroq:
        chat = DummyChat()

        def __init__(self, **kw):
            captured.update(kw)
            if init_error is not None:
                raise init_error

    monkeypatch.setattr(groq_translator, "Groq", DummyGroq)


def test_groq_translator_closes_httpx_client_on_success(monkeypatch):
    """回归：create_chat_completion 成功返回后必须关闭底层 httpx.Client，且 completion 可正常使用。"""
    from book_maker.translator import groq_translator

    captured: dict[str, Any] = {}
    _install_fake_groq(monkeypatch, captured, completion={"ok": True})

    # 云端场景（socks 代理 + 裸 IPv6 NO_PROXY）与既有代理断言保持一致
    monkeypatch.setenv("ALL_PROXY", "socks://127.0.0.1:7890")
    monkeypatch.setenv("NO_PROXY", "localhost,::1")

    client = groq_translator.GroqClient("sk-test", "simplified chinese")
    client.model = "llama3-8b-8192"
    completion = client.create_chat_completion("hello")

    http_client = captured["http_client"]
    assert isinstance(http_client, httpx.Client)
    assert http_client.is_closed is True
    assert completion == {"ok": True}

    # safe_httpx_kwargs 的代理挂载行为不受生命周期修复影响
    assert http_client.trust_env is False
    assert http_client._mounts


def test_groq_translator_closes_httpx_client_when_request_fails(monkeypatch):
    """回归：请求抛异常时也必须关闭底层 httpx.Client，异常原样向上传播。"""
    from book_maker.translator import groq_translator

    captured: dict[str, Any] = {}
    _install_fake_groq(monkeypatch, captured, request_error=RuntimeError("groq request failed"))

    client = groq_translator.GroqClient("sk-test", "simplified chinese")
    client.model = "llama3-8b-8192"
    with pytest.raises(RuntimeError, match="groq request failed"):
        client.create_chat_completion("hello")
    assert captured["http_client"].is_closed is True


def test_groq_translator_closes_httpx_client_when_groq_init_fails(monkeypatch):
    """回归：Groq 构造失败时同样必须关闭已创建的 httpx.Client。"""
    from book_maker.translator import groq_translator

    captured: dict[str, Any] = {}
    _install_fake_groq(monkeypatch, captured, init_error=RuntimeError("groq init failed"))

    client = groq_translator.GroqClient("sk-test", "simplified chinese")
    client.model = "llama3-8b-8192"
    with pytest.raises(RuntimeError, match="groq init failed"):
        client.create_chat_completion("hello")
    assert captured["http_client"].is_closed is True


def test_litellm_network_context_protects_loopback_and_restores_env(monkeypatch):
    """liteLLM 对本机目标临时剥离代理并合并 NO_PROXY，退出后完整恢复原 os.environ。"""
    from book_maker.translator.litellm_translator import _litellm_network_context

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("NO_PROXY", "corp.internal")

    with _litellm_network_context("http://127.0.0.1:11434/v1"):
        assert "HTTP_PROXY" not in os.environ
        assert "127.0.0.1" in os.environ["NO_PROXY"]
        assert "corp.internal" in os.environ["NO_PROXY"]

    # 退出上下文后恢复用户原环境
    assert os.environ["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert os.environ["NO_PROXY"] == "corp.internal"


def test_requests_socks5_without_pysocks_degrades_to_direct(monkeypatch, target_v4):
    """回归（复审）：PySocks(socks) 缺失时 requests 路径的 socks5 代理必须降级直连并告警，
    绝不让 session 发请求时抛 InvalidSchema: Missing dependencies for SOCKS support。

    环境复现基线：venv 中 socksio 已安装（httpx 路径正常）、PySocks 未安装。
    """
    import importlib.util

    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, *a, **kw):
        if name == "socks":
            return None  # 模拟 PySocks 未安装（socksio 不受影响，httpx 路径照常）
        return real_find_spec(name, *a, **kw)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7890")
    cloud_target = "https://api.openai.com/v1"

    # 1. requests 路径 resolve_proxy 降级直连 + 含 socks 的脱敏告警
    proxy_url, warnings = resolve_proxy(cloud_target, socks_dep="socks")
    assert proxy_url is None
    assert len(warnings) == 1
    assert "socks" in warnings[0] and "直连" in warnings[0]

    # 2. build_requests_session 绝不再把 socks5:// 写进 proxies（修复前此处写入）
    session, session_warnings = build_requests_session(target=cloud_target)
    assert session_warnings and "socks" in session_warnings[0]
    assert session.trust_env is False
    assert session.proxies == {"http": None, "https": None}

    # 3. 真实请求路径：修复前 session.get(云端) 抛 InvalidSchema 崩溃；
    #    降级直连后会话可正常发出真实请求（此处打到本地直连目标服务器）
    with session:
        resp = session.get(f"{target_v4.base_url}/v1/models", timeout=5)
    assert resp.status_code == 200
    assert resp.json()["via"] == "direct_v4"

    # 4. httpx 路径不受影响：socksio 已在，仍正常挂载归一化后的 socks5 代理
    kw, httpx_warnings = safe_httpx_kwargs(timeout=2, api_base=cloud_target)
    assert httpx_warnings == []
    assert kw["trust_env"] is False and kw.get("mounts")


def test_bind_security_warnings_and_credential_masking(monkeypatch):
    """0.0.0.0 / :: 必出明确安全警告；127.0.0.1 安全无告警；Tailscale 给远程信息提示；凭据永不泄露。"""
    assert classify_bind_host("127.0.0.1") == "loopback"
    assert describe_bind_security("127.0.0.1", 8723) == ("safe", None)

    assert classify_bind_host("0.0.0.0") == "wildcard"
    lvl_all, msg_all = describe_bind_security("0.0.0.0", 8723)
    assert lvl_all == "warning" and msg_all is not None
    assert "0.0.0.0:8723" in msg_all and "鉴权" in msg_all and "Tailscale" in msg_all

    lvl_v6, msg_v6 = describe_bind_security("::", 8723)
    assert lvl_v6 == "warning" and msg_v6 is not None

    assert classify_bind_host("100.64.5.6") == "tailscale"
    lvl_ts, msg_ts = describe_bind_security("100.64.5.6", 8723)
    assert lvl_ts == "info" and msg_ts is not None and "Tailscale" in msg_ts

    # 代理告警绝不泄露明文用户名/密码
    monkeypatch.setenv("HTTP_PROXY", "socks4://alice:super-secret-pw@127.0.0.1:7890")
    monkeypatch.setenv("BBM_TAILSCALE_CIDRS", "not-a-cidr")
    warns = validate_network_config(host="0.0.0.0", port=8723)
    joined = "\n".join(warns)
    assert "0.0.0.0:8723" in joined
    assert "not-a-cidr" in joined
    assert "socks4://127.0.0.1:7890" in joined
    assert "alice" not in joined and "super-secret-pw" not in joined


def test_real_runtime_health_check_and_chatgptapi_tailscale_direct(
    monkeypatch, mock_proxy, target_v4
):
    """验证本地模型健康检查与 ChatGPTAPI 客户端：本机与 Tailscale 均直连，云端挂代理。"""
    from book_maker.translator import ChatGPTAPI
    from webui.local_llm import runtime

    monkeypatch.setenv("HTTP_PROXY", mock_proxy.url)
    monkeypatch.setenv("HTTPS_PROXY", mock_proxy.url)
    monkeypatch.setenv("http_proxy", mock_proxy.url)

    # 1. llama-server 健康检查在全局代理下直连本机
    assert runtime.health_ok(target_v4.base_url, timeout=5) is True
    assert mock_proxy.requests == []
    assert any(r["path"] == "/health" for r in target_v4.requests)

    # 2. ChatGPTAPI：本机回环 & Tailscale 均直连无代理 mount，云端保留代理
    tr_local = ChatGPTAPI("sk-test", "simplified chinese", api_base=f"{target_v4.base_url}/v1")
    assert tr_local.openai_client._client.trust_env is False
    assert not tr_local.openai_client._client._mounts

    tr_ts = ChatGPTAPI("sk-test", "simplified chinese", api_base="http://100.64.9.8:8724/v1")
    assert tr_ts.openai_client._client.trust_env is False
    assert not tr_ts.openai_client._client._mounts

    tr_ts_dns = ChatGPTAPI("sk-test", "simplified chinese", api_base="http://gpu.tail1234.ts.net:8724/v1")
    assert tr_ts_dns.openai_client._client.trust_env is False
    assert not tr_ts_dns.openai_client._client._mounts

    tr_cloud = ChatGPTAPI("sk-test", "simplified chinese", api_base="https://api.example.com/v1")
    assert tr_cloud.openai_client._client.trust_env is False
    assert tr_cloud.openai_client._client._mounts

