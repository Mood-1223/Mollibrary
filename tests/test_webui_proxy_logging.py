"""代理安全客户端与持久化日志的离线测试。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不用 TestClient 起整个 webui app——直接调用路由函数 / 工具函数；
* 不发任何真实网络请求：openai.OpenAI 与 ChatGPTAPI 都用 stub 替换，
  safe_httpx_kwargs 只构造 transport（构造阶段无网络）；
* 日志写入 tmp_path，绝不污染 webui/logs。
"""

from __future__ import annotations

import asyncio
import logging

import pytest

import book_maker.utils as bm_utils
from book_maker.utils import safe_httpx_kwargs
from webui import server

KEY = "sk-test-0123456789abcdef"
SOCKS_ENV = {"ALL_PROXY": "socks://127.0.0.1:7890", "all_proxy": "socks://127.0.0.1:7890"}


def set_socks_env(monkeypatch, url="socks://127.0.0.1:7890"):
    for name in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
                 "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALL_PROXY", url)
    monkeypatch.setenv("all_proxy", url)


def mount_names(kwargs) -> set:
    mounts = kwargs.get("mounts") or {}
    return {type(v).__name__ if v is not None else "DIRECT" for v in mounts.values()}


# ---------------------------------------------------------------------------
# safe_httpx_kwargs：socks:// 归一化 / 回环直连 / 依赖缺失降级
# ---------------------------------------------------------------------------

def test_socks_scheme_normalized_to_socks5(monkeypatch):
    set_socks_env(monkeypatch, "socks://127.0.0.1:7890")
    kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base="https://api.example.com/v1")
    assert kwargs["trust_env"] is False
    assert mount_names(kwargs) == {"HTTPTransport"}  # socks5 也由 HTTPTransport 承载
    assert warnings == []
    # pattern → SOCKS 传输（原 socks:// 已归一化，请求经 SOCKS 代理发出）
    pools = {type(v._pool).__name__ for v in kwargs["mounts"].values()}
    assert pools == {"SOCKSProxy"}


def test_socks5h_scheme_normalized(monkeypatch):
    set_socks_env(monkeypatch, "socks5h://127.0.0.1:7890")
    kwargs, warnings = safe_httpx_kwargs()
    assert kwargs["trust_env"] is False
    assert mount_names(kwargs) == {"HTTPTransport"}
    assert warnings == []


def test_loopback_api_base_bypasses_proxy(monkeypatch):
    set_socks_env(monkeypatch)
    kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base="http://127.0.0.1:8080/v1")
    assert kwargs == {"trust_env": False, "timeout": 15}
    assert warnings == []


def test_no_proxy_env_keeps_default_trust_env(monkeypatch):
    set_socks_env(monkeypatch, "")
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    kwargs, warnings = safe_httpx_kwargs()
    assert kwargs == {"trust_env": True}
    assert warnings == []


def test_no_proxy_entries_mount_direct(monkeypatch):
    set_socks_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "api.example.com")
    monkeypatch.setenv("no_proxy", "api.example.com")
    kwargs, warnings = safe_httpx_kwargs()
    assert "DIRECT" in mount_names(kwargs)
    assert mount_names(kwargs) == {"HTTPTransport", "DIRECT"}
    assert warnings == []


def test_missing_socksio_degrades_with_warning(monkeypatch):
    set_socks_env(monkeypatch)
    real_find_spec = __import__("importlib").util.find_spec

    def fake_find_spec(name, *a, **kw):
        if name == "socksio":
            return None
        return real_find_spec(name, *a, **kw)

    monkeypatch.setattr(bm_utils.importlib.util, "find_spec", fake_find_spec)
    kwargs, warnings = safe_httpx_kwargs(api_base="https://api.example.com/v1")
    assert kwargs.get("mounts") is None  # 降级直连
    assert kwargs["trust_env"] is False
    assert len(warnings) == 1 and "socksio" in warnings[0]


def test_unsupported_scheme_ignored_with_warning(monkeypatch):
    set_socks_env(monkeypatch, "socks4://127.0.0.1:7890")
    kwargs, warnings = safe_httpx_kwargs()
    assert kwargs.get("mounts") is None
    assert len(warnings) == 1 and "socks4" in warnings[0]


# ---------------------------------------------------------------------------
# ChatGPTAPI 真实构造器：socks:// 环境下不再在创建阶段崩掉
# ---------------------------------------------------------------------------

def test_chatgptapi_constructor_survives_socks_env(monkeypatch):
    set_socks_env(monkeypatch)
    from book_maker.translator import ChatGPTAPI
    t = ChatGPTAPI(KEY, "simplified chinese", api_base="https://api.example.com/v1")
    http_client = t.openai_client._client
    assert http_client.trust_env is False
    assert http_client._mounts  # 显式挂载了归一化后的 socks5 代理

    t_local = ChatGPTAPI(KEY, "simplified chinese", api_base="http://127.0.0.1:8080/v1")
    assert not t_local.openai_client._client._mounts  # 本机 api_base：直连


# ---------------------------------------------------------------------------
# /api/model/verify、/api/models/fetch、/api/test_connection 在 socks 环境可用
# ---------------------------------------------------------------------------

class NullClient:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class StubTranslator:
    def __init__(self, key, language, api_base=None, translation_profile="standard", **kw):
        self.openai_client = NullClient()

    def set_gpt35_models(self, ollama_model=None, **kw):
        pass

    def translate(self, text, *a, **kw):
        return "STUB:" + text

    def create_messages(self, text, *a, **kw):
        return [{"role": "user", "content": text}]


class _Msg:
    content = "你好。"


class _Choice:
    message = _Msg()


class _Completion:
    choices = [_Choice()]


class _Chat:
    class completions:
        @staticmethod
        def create(**kw):
            return _Completion()


class StubOpenAI:
    chat = _Chat

    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    class _Models:
        def list(self):
            class _Row:
                def __init__(self, id):
                    self.id = id

            class _Page(list):  # OpenAI 分页对象：.data 属性 + 可迭代
                @property
                def data(self):
                    return list(self)
            return _Page([_Row("b-model"), _Row("a-model")])

    @property
    def models(self):
        return self._Models()


@pytest.fixture
def route_stubs(monkeypatch):
    monkeypatch.setattr("book_maker.translator.ChatGPTAPI", StubTranslator)
    monkeypatch.setattr("openai.OpenAI", StubOpenAI)


def test_verify_ok_under_socks_env(route_stubs, monkeypatch, caplog):
    set_socks_env(monkeypatch)
    caplog.set_level(logging.INFO, logger="webui")
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="https://api.example.com/v1", model_name="m1")))
    assert result["ok"] is True
    assert result["stages"]["models"]["count"] == 2
    assert "Unknown scheme" not in str(result)
    # 结构化日志落盘且不含密钥
    joined = "\n".join(str(r.getMessage()) for r in caplog.records)
    assert "model.verify" in joined
    assert KEY not in joined


def test_verify_surfaces_proxy_degradation_in_stage_error(route_stubs, monkeypatch):
    set_socks_env(monkeypatch)
    real_find_spec = __import__("importlib").util.find_spec

    def fake_find_spec(name, *a, **kw):
        if name == "socksio":
            return None
        return real_find_spec(name, *a, **kw)

    monkeypatch.setattr(bm_utils.importlib.util, "find_spec", fake_find_spec)
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="https://api.example.com/v1", model_name="m1")))
    assert result["ok"] is True  # 降级直连，不阻断验证
    assert result["warnings"] and "socksio" in result["warnings"][0]
    assert "Unknown scheme" not in str(result)


def test_verify_loopback_under_proxy_env(route_stubs, monkeypatch):
    set_socks_env(monkeypatch)
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="http://127.0.0.1:8080/v1", model_name="m1")))
    assert result["ok"] is True
    assert result["warnings"] == []


def test_fetch_models_ok_under_socks_env(route_stubs, monkeypatch):
    set_socks_env(monkeypatch)
    result = asyncio.run(server.fetch_models(
        server.FetchModelsPayload(api_base="https://api.example.com/v1", api_key=KEY)))
    assert result["ok"] is True
    assert result["models"] == ["a-model", "b-model"]


def test_test_connection_ok_under_socks_env(monkeypatch):
    """test_connection 两种风格都只发列表类 GET（契约 §1.4）。"""
    set_socks_env(monkeypatch)
    monkeypatch.setattr("openai.OpenAI", StubOpenAI)
    result = asyncio.run(server.test_connection(server.TestConnPayload(
        api_key=KEY, api_base="https://api.example.com/v1", model_name="m1")))
    assert result["ok"] is True
    assert result["text"] == "OpenAI 兼容接口连接成功，发现 2 个模型"


# ---------------------------------------------------------------------------
# 日志脱敏与持久化
# ---------------------------------------------------------------------------

def test_scrub_error_masks_key_and_proxy_credentials():
    exc = RuntimeError("connect to socks5://alice:secret-pw@127.0.0.1:7890 failed with " + KEY)
    scrubbed = server._scrub_error(exc, KEY)
    assert KEY not in scrubbed
    assert "alice" not in scrubbed and "secret-pw" not in scrubbed
    assert "socks5://***@127.0.0.1:7890" in scrubbed


class LeakyOpenAI(StubOpenAI):
    """models.list 阶段抛出带回显的异常（SDK 偶发把配置拼进报错文本）。"""

    class _Models:
        def list(self):
            raise RuntimeError(
                f"Connection error: socks5://alice:hunter2@127.0.0.1:7890, api_key={KEY}")

    @property
    def models(self):
        return self._Models()


def test_test_connection_error_response_and_log_both_scrubbed(monkeypatch, caplog):
    """/api/test_connection：响应与持久日志同等脱敏，秘密零回显。"""
    set_socks_env(monkeypatch)
    monkeypatch.setattr("openai.OpenAI", LeakyOpenAI)
    caplog.set_level(logging.INFO, logger="webui")
    result = asyncio.run(server.test_connection(server.TestConnPayload(
        api_key=KEY, api_base="https://api.example.com/v1", model_name="m1")))
    assert result["ok"] is False
    assert KEY not in result["error"] and "****" in result["error"]
    assert "alice" not in result["error"] and "hunter2" not in result["error"]
    assert "socks5://***@127.0.0.1:7890" in result["error"]
    joined = "\n".join(str(r.getMessage()) for r in caplog.records)
    assert KEY not in joined and "hunter2" not in joined and "alice" not in joined


def test_fetch_models_error_response_scrubbed(monkeypatch):
    class LeakyOpenAI(StubOpenAI):
        class _Models:
            def list(self):
                raise RuntimeError(
                    f"connect socks5://alice:hunter2@127.0.0.1:7890 failed (key={KEY})")

        @property
        def models(self):
            return self._Models()

    monkeypatch.setattr("openai.OpenAI", LeakyOpenAI)
    result = asyncio.run(server.fetch_models(
        server.FetchModelsPayload(api_base="https://api.example.com/v1", api_key=KEY)))
    assert result["ok"] is False
    assert KEY not in result["error"] and "****" in result["error"]
    assert "alice" not in result["error"] and "hunter2" not in result["error"]


def test_task_push_log_masks_secrets(caplog):
    caplog.set_level(logging.INFO, logger="webui")
    tm = server.TaskManager()
    tm._secrets = [KEY]
    tm.push_log(f"启动任务 key={KEY} book.epub")
    line = tm.logs[-1]
    assert KEY not in line and "****" in line
    assert all(KEY not in str(r.getMessage()) for r in caplog.records)


def test_task_push_log_scrubs_proxy_credentials_in_all_outlets(caplog):
    """含代理凭据的子进程异常行：/api/task/logs 队列、SSE/UI 广播、
    持久 server.log 三个出口都不留用户名/密码，scheme/host/port 保留。"""
    caplog.set_level(logging.INFO, logger="webui")
    tm = server.TaskManager()
    tm._secrets = [KEY]
    q = tm.subscribe()
    tm.push_log(
        f"任务异常: connect to socks5://alice:hunter2@127.0.0.1:1080 failed (api_key={KEY})")

    # 出口1：logs 队列（GET /api/task/logs 的数据源）
    line = tm.logs[-1]
    assert "alice" not in line and "hunter2" not in line
    assert "socks5://***@127.0.0.1:1080" in line
    assert KEY not in line and "****" in line

    # 出口2：SSE/UI 广播（subscribe 队列里的 log 事件）
    ev = q.get_nowait()
    assert ev["type"] == "log"
    assert ev["line"] == line

    # 出口3：持久日志（webui/logs/server.log 的数据源）
    joined = "\n".join(str(r.getMessage()) for r in caplog.records)
    assert "alice" not in joined and "hunter2" not in joined and KEY not in joined


def test_scrub_url_credentials_keeps_scheme_host_port():
    scrub = server.scrub_url_credentials
    assert scrub("socks5://alice:hunter2@127.0.0.1:1080 died") == "socks5://***@127.0.0.1:1080 died"
    assert scrub("http://alice@host:8080/v1") == "http://***@host:8080/v1"  # 仅用户名也清
    assert scrub("HTTPS://U:P@Host/path") == "HTTPS://***@Host/path"        # scheme 大小写不敏感
    assert scrub("plain text 127.0.0.1:7890") == "plain text 127.0.0.1:7890"


def test_scrub_url_credentials_leaves_plain_text_alone():
    scrub = server.scrub_url_credentials
    for text in (
        "邮箱 a@b.com 与 https://github.com/user/repo.git 正常",
        "query 里的 @ 不误删：https://x.io?mail=a@b.c",
        "fragment 同理：https://y.io#sec@z",
        "无 scheme 的 user:pass@host 不动",
    ):
        assert scrub(text) == text, text


def test_setup_logging_writes_rotating_file(tmp_path):
    logger = logging.Logger("webui-test", level=logging.INFO)
    saved = server.LOG
    server.LOG = logger
    try:
        server.setup_logging(tmp_path)
        logger.info("hello %s", "file")
        log_file = tmp_path / "server.log"
        content = log_file.read_text(encoding="utf-8")
        assert "hello file" in content
    finally:
        server.LOG = saved


def test_server_logs_endpoint_returns_tail(tmp_path, monkeypatch):
    log_file = tmp_path / "server.log"
    log_file.write_text("\n".join(f"line{i}" for i in range(50)) + "\n", encoding="utf-8")
    monkeypatch.setattr(server, "LOG_FILE", log_file)
    r = asyncio.run(server.server_logs(limit=10))
    assert r["exists"] is True
    assert len(r["lines"]) == 10 and r["lines"][-1] == "line49"

    monkeypatch.setattr(server, "LOG_FILE", tmp_path / "missing.log")
    r = asyncio.run(server.server_logs())
    assert r["exists"] is False and r["lines"] == []


def test_safe_proxy_desc_strips_credentials():
    assert bm_utils.safe_proxy_desc("socks5://u:p@127.0.0.1:7890") == "socks5://127.0.0.1:7890"
    assert bm_utils.safe_proxy_desc("http://127.0.0.1:7890") == "http://127.0.0.1:7890"


# ---------------------------------------------------------------------------
# 回归：no_proxy 裸 IPv6 / 非法代理值（线上故障 InvalidURL: Invalid port ':1'）
# 桌面代理客户端常导出 no_proxy=localhost,127.0.0.1,::1,…；裸 IPv6 拼成
# mount pattern ``all://::1`` 后 httpx 解析为空 host + 端口 ':1'，
# httpx.Client 创建阶段即抛 InvalidURL，模型验证/翻译全部立即失败。
# ---------------------------------------------------------------------------

def clear_proxy_env(monkeypatch):
    for name in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
                 "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)


def test_no_proxy_bare_ipv6_does_not_break_client(monkeypatch):
    """核心回归：no_proxy 含 '::1' 时 mount pattern 归一化为 all://[::1]，
    httpx.Client 创建阶段不再抛 InvalidURL: Invalid port ':1'。"""
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:7890")
    kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base="https://api.deepseek.com")
    assert "all://[::1]" in kwargs["mounts"]
    assert "all://::1" not in kwargs["mounts"]
    assert kwargs["mounts"]["all://[::1]"] is None  # no_proxy 语义保留：::1 直连
    import httpx
    with httpx.Client(**kwargs):  # 修复前这里抛 InvalidURL
        pass
    assert warnings == []


def test_no_proxy_bare_ipv6_preserves_proxy_for_other_hosts(monkeypatch):
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:7890")
    kwargs, warnings = safe_httpx_kwargs(api_base="https://api.example.com/v1")
    assert warnings == []
    assert type(kwargs["mounts"]["all://"]).__name__ == "HTTPTransport"  # 其余流量仍走代理
    assert kwargs["mounts"]["all://[::1]"] is None


@pytest.mark.parametrize("value", ["", ":1", "http://:1", "socks5://:1", "http://[::1"])
def test_invalid_proxy_values_fall_back_to_direct_with_warning(monkeypatch, value):
    clear_proxy_env(monkeypatch)
    if value == "":
        monkeypatch.setenv("http_proxy", "")
        kwargs, warnings = safe_httpx_kwargs()
        assert kwargs == {"trust_env": True}  # 空值等价未设置
        return
    monkeypatch.setenv("http_proxy", value)
    kwargs, warnings = safe_httpx_kwargs(api_base="https://api.example.com/v1")
    assert len(warnings) == 1, "非法代理值必须给出可见告警"
    assert "直连" in warnings[0]
    assert kwargs["trust_env"] is False      # 不再回退 trust_env=True
    assert not kwargs.get("mounts")          # 降级直连
    import httpx
    with httpx.Client(**kwargs):  # 修复前 httpx.Proxy/httpx.Client 阶段抛 InvalidURL
        pass


@pytest.mark.parametrize("value", [
    "http://127.0.0.1:7890",
    "https://127.0.0.1:7890",
    "socks5://127.0.0.1:1080",
    "127.0.0.1:7890",                    # 缺 scheme 的手填形式 → 按 http 代理
    "http://user:pass@127.0.0.1:7890",   # 带凭据：合法，照常挂载
])
def test_valid_proxy_forms_are_mounted(monkeypatch, value):
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("http_proxy", value)
    kwargs, warnings = safe_httpx_kwargs(api_base="https://api.example.com/v1")
    assert warnings == []
    assert type(kwargs["mounts"]["http://"]).__name__ == "HTTPTransport"
    import httpx
    with httpx.Client(**kwargs):
        pass


def test_valid_proxy_warning_never_leaks_credentials(monkeypatch):
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("http_proxy", "socks4://alice:hunter2@127.0.0.1:7890")  # scheme 不受支持
    kwargs, warnings = safe_httpx_kwargs()
    assert len(warnings) == 1
    assert "alice" not in warnings[0] and "hunter2" not in warnings[0]
    assert "socks4://127.0.0.1:7890" in warnings[0]


def test_chatgptapi_constructor_survives_invalid_proxy_env(monkeypatch):
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:7890")
    from book_maker.translator import ChatGPTAPI
    t = ChatGPTAPI(KEY, "simplified chinese", api_base="https://api.deepseek.com")
    assert t.openai_client._client.trust_env is False
    assert t.openai_client._client._mounts  # 代理仍按 no_proxy 规则挂载


def test_claude_constructor_survives_invalid_proxy_env(monkeypatch, capsys):
    """anthropic 风格（claude_translator）同样不得在非法代理环境下创建即崩。"""
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("http_proxy", "http://:1")
    from book_maker.translator.claude_translator import Claude
    t = Claude(KEY, "simplified chinese", api_base="https://api.anthropic.com")
    assert t.client._client.trust_env is False
    out = capsys.readouterr().out
    # claude_translator 用 rich.print（[proxy] 是 rich 标记不会原样输出），
    # 告警文案本体必须可见
    assert "系统代理" in out and "直连" in out and ":1" in out


def test_xai_constructor_mounts_normalized_socks(monkeypatch):
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("https_proxy", "socks://127.0.0.1:7890")
    from book_maker.translator.xai_translator import XAIClient
    t = XAIClient(KEY, "simplified chinese", api_base="https://api.x.ai/v1")
    assert t.openai_client._client.trust_env is False
    assert t.openai_client._client._mounts


def test_classify_failure_invalid_proxy_url_is_actionable():
    logs = [
        "Traceback (most recent call last):",
        '  File "book_maker/translator/chatgptapi_translator.py", line 102, in __init__',
        "    httpx.Client(**_client_kwargs)",
        "httpx.InvalidURL: Invalid port ':1'",
    ]
    cause, summary = server.classify_failure(logs, 1)
    assert cause == "bad_proxy"
    assert "代理" in summary
    assert "http_proxy" in summary  # 给出可检查的环境变量名
    assert KEY not in summary


def test_fetch_models_survives_bare_ipv6_no_proxy(route_stubs, monkeypatch):
    """/api/models/fetch 端到端：线上故障环境（no_proxy 含 ::1）不再失败。"""
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1,192.168.0.0/16")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:7890")
    result = asyncio.run(server.fetch_models(
        server.FetchModelsPayload(api_base="https://api.example.com/v1", api_key=KEY)))
    assert result["ok"] is True
    assert result["models"] == ["a-model", "b-model"]
    assert "InvalidURL" not in str(result)


def test_fetch_models_error_adds_proxy_hint(monkeypatch):
    clear_proxy_env(monkeypatch)

    class ProxyBoomOpenAI(StubOpenAI):
        class _Models:
            def list(self):
                raise RuntimeError("InvalidURL: Invalid port ':1'")

        @property
        def models(self):
            return self._Models()

    monkeypatch.setattr("openai.OpenAI", ProxyBoomOpenAI)
    result = asyncio.run(server.fetch_models(
        server.FetchModelsPayload(api_base="https://api.example.com/v1", api_key=KEY)))
    assert result["ok"] is False
    assert "http_proxy" in result["error"] and "no_proxy" in result["error"]
