"""api_style（OpenAI 兼容 / Anthropic 兼容端点）与 Calibre 探测的离线测试。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不起整个 webui app —— 直接调用路由函数 / 工具函数；
* 不发任何真实网络请求：openai.OpenAI、anthropic 与 httpx 全部用 stub 替换
  （anthropic 列表走 fetch_anthropic_model_ids 的模块注入边界）；
* config.json / 书库 / runs 目录全部落在 tmp_path，绝不碰真实用户数据。
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

from webui import server

KEY = "sk-test-0123456789abcdef"

_PROXY_ENV_VARS = (
    "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
    "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy",
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """本文件所有用例的全局隔离（同 test_webui_server_endpoints.py 的夹具模式）。"""
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local_model.json")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    books = tmp_path / "books"
    books.mkdir()
    (books / "book.epub").write_bytes(b"x")
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last_task.json")
    for name in _PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    isolated_log = logging.Logger("webui.api-style", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)


# ---------------------------------------------------------------------------
# derive_api_style：推导 / 显式 / 存储覆盖的优先级
# ---------------------------------------------------------------------------

def test_derive_api_style_from_base():
    assert server.derive_api_style("https://proxy.example.com/anthropic") == "anthropic"
    assert server.derive_api_style("https://api.openai.com/v1") == "openai"
    assert server.derive_api_style("") == "openai"


def test_derive_api_style_explicit_and_stored_override():
    # 显式传参 > 存储覆盖
    assert server.derive_api_style("https://x/v1", explicit="anthropic",
                                   stored="openai") == "anthropic"
    assert server.derive_api_style("https://x/anthropic", explicit="",
                                   stored="openai") == "openai"
    assert server.derive_api_style("https://x/v1", explicit="auto",
                                   stored="anthropic") == "anthropic"
    # 存储值非法时回到推导
    assert server.derive_api_style("https://x/anthropic", stored="grpc") == "anthropic"
    # 大小写不敏感
    assert server.derive_api_style("https://x/v1", explicit="Anthropic") == "anthropic"


def test_validate_api_style_override_rules():
    assert server.validate_api_style_override("openai") == "openai"
    assert server.validate_api_style_override(" ANTHROPIC ") == "anthropic"
    assert server.validate_api_style_override("") is None       # 删除存储键
    assert server.validate_api_style_override("auto") is None
    with pytest.raises(HTTPException) as e:
        server.validate_api_style_override("grpc")
    assert e.value.status_code == 400


# ---------------------------------------------------------------------------
# GET /api/config：平铺 api_style = 推导值；cloud.api_style = 存储覆盖（空 = 自动）
# ---------------------------------------------------------------------------

def test_get_config_api_style_defaults():
    out = asyncio.run(server.get_config())
    assert out["api_style"] == "openai"      # 空 api_base → openai
    assert out["cloud"]["api_style"] == ""   # 未显式覆盖


def test_get_config_api_style_derived_from_base(tmp_path):
    (server.CONFIG_PATH).write_text(
        json.dumps({"api_base": "https://proxy.example.com/anthropic"}), encoding="utf-8")
    out = asyncio.run(server.get_config())
    assert out["api_style"] == "anthropic"
    assert out["cloud"]["api_style"] == ""   # 推导值不算“显式覆盖”


def test_put_config_api_style_roundtrip():
    # 显式存储
    out = asyncio.run(server.put_config({"cloud": {"api_style": "anthropic"}}))
    assert out["cloud"]["api_style"] == "anthropic"
    assert out["api_style"] == "anthropic"   # 即使 api_base 不含 /anthropic 也生效
    on_disk = json.loads(Path(server.CONFIG_PATH).read_text(encoding="utf-8"))
    assert on_disk["api_style"] == "anthropic"

    # 平铺别名同样可写
    out = asyncio.run(server.put_config({"api_style": "openai"}))
    assert out["api_style"] == "openai"

    # "" / auto → 删除存储键，回到推导
    asyncio.run(server.put_config({"cloud": {"api_style": ""}}))
    assert json.loads(Path(server.CONFIG_PATH).read_text(encoding="utf-8")).get("api_style") is None
    out = asyncio.run(server.put_config({"cloud": {"api_style": "auto"}}))
    assert out["cloud"]["api_style"] == ""

    # 非法值 400 且不落盘
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.put_config({"cloud": {"api_style": "websocket"}}))
    assert e.value.status_code == 400
    assert "api_style" not in json.loads(Path(server.CONFIG_PATH).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# build_command / task_start：anthropic → model:"claude"，openai → chatgptapi
# ---------------------------------------------------------------------------

def test_build_command_routes_anthropic(tmp_path):
    monkey_runs = tmp_path / "runs"
    monkey_runs.mkdir(exist_ok=True)
    saved_runs = server.RUNS_DIR
    server.RUNS_DIR = monkey_runs
    try:
        cmd, cfg_path = server.TaskManager.build_command(
            {"book": "book.epub", "api_style": "anthropic", "model_name": "claude-3-5",
             "api_key": KEY, "api_base": ""}, resume=False)
        cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        assert cfg["model"] == "claude"
        assert cfg["api_base"] == "https://api.anthropic.com"  # anthropic 空基址默认
        assert all(KEY not in part for part in cmd)

        cmd, cfg_path = server.TaskManager.build_command(
            {"book": "book.epub", "api_style": "openai",
             "api_key": KEY, "api_base": "https://api.example.com/v1"}, resume=False)
        cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        assert cfg["model"] == "chatgptapi"
    finally:
        server.RUNS_DIR = saved_runs


def test_build_command_anthropic_passes_model_name(tmp_path):
    """Anthropic 兼容路线：model=claude 且 model_name 原样透传
    （cli.py → options.ollama_model → Claude.set_model，选中模型不被硬编码顶掉）。"""
    saved_runs = server.RUNS_DIR
    runs = tmp_path / "runs_bc"
    runs.mkdir()
    server.RUNS_DIR = runs
    try:
        cmd, cfg_path = server.TaskManager.build_command(
            {"book": "book.epub", "api_style": "anthropic", "model_name": "deepseek-reasoner",
             "api_key": KEY, "api_base": "https://api.deepseek.com/anthropic"}, resume=False)
        cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        assert cfg["model"] == "claude"
        assert cfg["model_name"] == "deepseek-reasoner"   # 透传，不丢
    finally:
        server.RUNS_DIR = saved_runs


def test_claude_translator_model_name_default_and_set_model():
    """Claude 翻译器：默认模型 id + set_model 注入口（离线构造，无网络）。"""
    from book_maker.translator import Claude

    t = Claude("sk-offline-abcdef123456", "simplified chinese",
               api_base="http://127.0.0.1:9", model_name="deepseek-chat")
    assert t.translate_model_name == "deepseek-chat"

    default = Claude("sk-offline-abcdef123456", "simplified chinese")
    assert default.translate_model_name == "claude-3-haiku-20240307"

    default.set_model("custom-anthropic-model")   # 非空才覆盖
    assert default.translate_model_name == "custom-anthropic-model"
    default.set_model("")                          # 空 / None 不动
    default.set_model(None)
    default.set_model("   ")
    assert default.translate_model_name == "custom-anthropic-model"


def test_claude_translator_uses_model_name_in_create(monkeypatch):
    """translate() 的 messages.create 必须携带注入的模型 id（客户端替身，不发请求）。"""
    from book_maker.translator import claude_translator as mod

    created = {}

    class _StubAnthropic:
        def __init__(self, **kw):
            pass

        class messages:
            @staticmethod
            def create(**kw):
                created.update(kw)

                class _Blk:
                    text = "ZH"

                class _Result:
                    content = [_Blk()]

                return _Result()

    monkeypatch.setattr(mod, "Anthropic", _StubAnthropic)
    t = mod.Claude("sk-offline-abcdef123456", "simplified chinese",
                   api_base="http://127.0.0.1:9", model_name="deepseek-reasoner")
    out = t.translate("hello")
    assert out == "ZH"
    assert created["model"] == "deepseek-reasoner"
    assert created["max_tokens"] == 4096


class FakeProc:
    """TaskManager.start 的最小子进程替身：stdout 立即 EOF，退出码 0。"""

    def __init__(self):
        self.pid = 4321
        self.stdout = self

    def readline(self):
        return ""

    def wait(self):
        return 0


def test_task_start_anthropic_base_routes_to_claude(tmp_path, monkeypatch):
    # api_base 含 /anthropic（回环地址免 Key）→ 临时 config 的 model 应为 claude
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        await server.task_start(server.StartPayload(
            book="book.epub", model_source="cloud",
            api_base="http://127.0.0.1:9/anthropic", model_name="m1"))
        # 临时配置只在子进程运行期存在（终态即清理），运行期读取
        cfg = json.loads((server.RUNS_DIR / "task_config.json").read_text(encoding="utf-8"))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        assert not (server.RUNS_DIR / "task_config.json").exists()  # 终态清理
        return cfg

    cfg = asyncio.run(scenario())
    assert cfg["model"] == "claude"
    runs = server.load_runs_index()
    assert runs and runs[0]["api_style"] == "anthropic"


def test_task_start_local_forces_openai_style(tmp_path, monkeypatch):
    lm = tmp_path / "local_model.json"
    lm.write_text(json.dumps({"api_base": "http://127.0.0.1:9999/v1", "model": "hymt2-local"}),
                  encoding="utf-8")
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", lm)
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:9999/v1")

    async def _stub_local_ready(api_base, model_name=""):
        return {"ok": True, "api_base": api_base, "models": [model_name or "hymt2-local"]}

    monkeypatch.setattr(server, "ensure_local_service_ready", _stub_local_ready)
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        await server.task_start(server.StartPayload(book="book.epub", model_source="local"))
        cfg = json.loads((server.RUNS_DIR / "task_config.json").read_text(encoding="utf-8"))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        return cfg

    cfg = asyncio.run(scenario())
    assert cfg["model"] == "chatgptapi"
    assert server.load_runs_index()[0]["api_style"] == "openai"


def test_task_start_stored_style_override_wins(tmp_path, monkeypatch):
    Path(server.CONFIG_PATH).write_text(
        json.dumps({"api_style": "anthropic", "api_key": KEY,
                    "api_base": "https://api.example.com/v1"}), encoding="utf-8")
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        # api_base 不含 /anthropic，但存储覆盖生效
        await server.task_start(server.StartPayload(book="book.epub", model_source="cloud",
                                                    api_key="****tkey"))
        cfg = json.loads((server.RUNS_DIR / "task_config.json").read_text(encoding="utf-8"))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        return cfg

    cfg = asyncio.run(scenario())
    assert cfg["model"] == "claude"


def test_scheduler_style_start_honors_stored_api_style(tmp_path, monkeypatch):
    """M2：调度器式启动（直调 TASK.start、payload 无 api_style）必须与手动任务
    同一解析点——存储覆盖生效、临时 config 路由 claude、runs 记录与实际一致。"""
    Path(server.CONFIG_PATH).write_text(
        json.dumps({"api_style": "anthropic", "api_key": KEY,
                    "api_base": "https://api.example.com/v1"}), encoding="utf-8")
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        # 与 ScheduleManager.tick 同构：payload 不带 api_style
        await server.TASK.start({"book": str(server.BOOKS_DIR / "book.epub"),
                                 "model_source": "cloud", "api_key": KEY,
                                 "api_base": "https://api.example.com/v1"}, resume=False)
        cfg = json.loads((server.RUNS_DIR / "task_config.json").read_text(encoding="utf-8"))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        return cfg

    cfg = asyncio.run(scenario())
    assert cfg["model"] == "claude"                        # 实际路由 anthropic
    assert server.load_runs_index()[0]["api_style"] == "anthropic"  # 记录 = 实际


def test_scheduler_style_start_derives_from_anthropic_base(tmp_path, monkeypatch):
    """调度器式启动：api_base 含 /anthropic 也走同一解析点推导。"""
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        await server.TASK.start({"book": str(server.BOOKS_DIR / "book.epub"),
                                 "model_source": "cloud", "api_key": KEY,
                                 "api_base": "https://proxy.example.com/anthropic"},
                                resume=False)
        cfg = json.loads((server.RUNS_DIR / "task_config.json").read_text(encoding="utf-8"))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        return cfg

    cfg = asyncio.run(scenario())
    assert cfg["model"] == "claude"
    assert server.load_runs_index()[0]["api_style"] == "anthropic"


def test_task_start_empty_key_falls_back_to_stored():
    """M1：cloud 来源、payload 无 Key 时回落存量云端 Key；两边都没有才 400。"""
    Path(server.CONFIG_PATH).write_text(
        json.dumps({"api_key": KEY, "api_base": "https://api.example.com/v1"}), encoding="utf-8")
    seen = {}

    class FakeTask:
        async def start(self, payload, resume=None, on_complete=None):
            seen.update(payload)
            return {"state": "running"}

    saved_task = server.TASK
    server.TASK = FakeTask()
    try:
        asyncio.run(server.task_start(server.StartPayload(
            book="book.epub", model_source="cloud", api_key="")))
        assert seen["api_key"] == KEY                  # 存量 Key 回落
    finally:
        server.TASK = saved_task

    # 两边都没有 → 仍 400
    Path(server.CONFIG_PATH).write_text("{}", encoding="utf-8")

    class NeverTask:
        async def start(self, payload, resume=None, on_complete=None):
            raise AssertionError("不应启动")

    server.TASK = NeverTask()
    try:
        with pytest.raises(HTTPException) as e:
            asyncio.run(server.task_start(server.StartPayload(
                book="book.epub", model_source="cloud", api_key="")))
        assert e.value.status_code == 400
    finally:
        server.TASK = saved_task


def test_unhandled_exception_log_masked(monkeypatch):
    """m4：兜底异常处理打日志前脱敏（api_key / 代理 userinfo），不透传 exc_info。"""
    import logging
    import types

    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record.getMessage())
    capturing = logging.Logger("webui.mask-test", level=logging.INFO)
    capturing.addHandler(handler)
    monkeypatch.setattr(server, "LOG", capturing)
    saved_secrets = server.TASK._secrets
    server.TASK._secrets = [KEY]
    try:
        request = types.SimpleNamespace(method="GET",
                                        url=types.SimpleNamespace(path="/api/x"))
        asyncio.run(server._unhandled_exception(
            request, RuntimeError(f"boom with {KEY} and socks5://alice:hunter2@h:1080")))
    finally:
        server.TASK._secrets = saved_secrets
    joined = "\n".join(records)
    assert joined, "应有一条脱敏后的 error 日志"
    assert KEY not in joined and "****" in joined
    assert "alice" not in joined and "hunter2" not in joined
    assert "Traceback" not in joined  # 不透传 exc_info


# ---------------------------------------------------------------------------
# models/fetch：anthropic 风格头 + openai 风格（全部 mock，零外网）
# ---------------------------------------------------------------------------

class StubHttpxResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class StubHttpxClient:
    """httpx.Client 替身：记录请求 URL 与头，返回固定模型列表。"""

    calls: list[dict] = []

    def __init__(self, **kw):
        StubHttpxClient.calls.append({"kwargs": kw})

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, headers=None, timeout=None):
        StubHttpxClient.calls[-1]["url"] = url
        StubHttpxClient.calls[-1]["headers"] = headers or {}
        return StubHttpxResponse({"data": [{"id": "claude-3-5-sonnet"},
                                           {"id": "claude-3-haiku"}]})


class AssertNoOpenAI:
    """openai.OpenAI 哨兵：anthropic 风格绝不构造 OpenAI 客户端。"""

    def __init__(self, **kw):
        raise AssertionError("anthropic 风格不应构造 OpenAI 客户端")


def test_fetch_models_anthropic_style_headers(monkeypatch):
    import httpx
    monkeypatch.setattr(httpx, "Client", StubHttpxClient)
    monkeypatch.setattr("openai.OpenAI", AssertNoOpenAI)
    StubHttpxClient.calls.clear()
    r = asyncio.run(server.fetch_models(server.FetchModelsPayload(
        api_base="https://proxy.example.com/anthropic", api_key=KEY, api_style="anthropic")))
    assert r["ok"] is True
    assert r["models"] == ["claude-3-5-sonnet", "claude-3-haiku"]
    call = StubHttpxClient.calls[-1]
    assert call["url"] == "https://proxy.example.com/anthropic/v1/models"
    # Anthropic 风格认证头：x-api-key + anthropic-version
    assert call["headers"]["x-api-key"] == KEY
    assert call["headers"]["anthropic-version"] == server.ANTHROPIC_VERSION_HEADER


def test_fetch_models_anthropic_base_autoderives(monkeypatch):
    import httpx
    monkeypatch.setattr(httpx, "Client", StubHttpxClient)
    monkeypatch.setattr("openai.OpenAI", AssertNoOpenAI)
    StubHttpxClient.calls.clear()
    r = asyncio.run(server.fetch_models(server.FetchModelsPayload(
        api_base="https://x.example/anthropic/v1", api_key=KEY)))  # 无显式 style → 推导
    assert r["ok"] is True
    assert StubHttpxClient.calls[-1]["url"] == "https://x.example/anthropic/v1/models"


def test_fetch_models_openai_style_unchanged(monkeypatch):
    class StubModels:
        def list(self):
            class _Row:
                def __init__(self, id):
                    self.id = id

            class _Page(list):  # OpenAI 分页对象：.data 属性 + 可迭代
                @property
                def data(self):
                    return list(self)

            return _Page([_Row("b"), _Row("a")])

    class StubOpenAI:
        def __init__(self, **kw):
            assert kw.get("api_key") == KEY
            self.models = StubModels()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr("openai.OpenAI", StubOpenAI)
    r = asyncio.run(server.fetch_models(server.FetchModelsPayload(
        api_base="https://api.example.com/v1", api_key=KEY)))
    assert r["ok"] is True and r["models"] == ["a", "b"]


def test_fetch_models_masked_key_falls_back(monkeypatch):
    import httpx
    Path(server.CONFIG_PATH).write_text(json.dumps({"api_key": KEY}), encoding="utf-8")
    monkeypatch.setattr(httpx, "Client", StubHttpxClient)
    StubHttpxClient.calls.clear()
    r = asyncio.run(server.fetch_models(server.FetchModelsPayload(
        api_base="https://x.example/anthropic", api_key="****cdef", api_style="anthropic")))
    assert r["ok"] is True
    assert StubHttpxClient.calls[-1]["headers"]["x-api-key"] == KEY


# ---------------------------------------------------------------------------
# test_connection：anthropic 风格只发列表类 GET（零 completion）；openai 风格保持试译
# ---------------------------------------------------------------------------

class NullClient:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class StubTranslator:
    calls: list[dict] = []

    def __init__(self, key, language, api_base=None, translation_profile="standard", **kw):
        self.openai_client = NullClient()
        StubTranslator.calls.append({"key": key, "api_base": api_base})

    def set_gpt35_models(self, ollama_model=None, **kw):
        pass

    def translate(self, text, *a, **kw):
        return "STUB:" + text

    def create_messages(self, text, *a, **kw):
        return [{"role": "user", "content": text}]


def test_test_connection_anthropic_is_list_only(monkeypatch):
    import httpx
    monkeypatch.setattr(httpx, "Client", StubHttpxClient)
    # 注意顺序：先绑定 book_maker.translator.ChatGPTAPI 的替身，再动 openai.OpenAI——
    # 若反过来，chatgptapi_translator 首次导入会把哨兵类永久绑定进 sys.modules。
    monkeypatch.setattr("book_maker.translator.ChatGPTAPI", StubTranslator)
    monkeypatch.setattr("openai.OpenAI", AssertNoOpenAI)
    StubTranslator.calls.clear()
    StubHttpxClient.calls.clear()
    r = asyncio.run(server.test_connection(server.TestConnPayload(
        api_base="https://proxy.example.com/anthropic", api_key=KEY, api_style="anthropic")))
    assert r["ok"] is True
    assert "2 个模型" in r["text"]
    assert StubTranslator.calls == []                       # 零 completion
    headers = StubHttpxClient.calls[-1]["headers"]
    assert headers["x-api-key"] == KEY and "anthropic-version" in headers


def test_test_connection_openai_is_list_only(monkeypatch):
    """openai 风格同样只发列表类 GET（契约 §1.4）：models.list 计数，零 completion。"""
    created = []

    def fake_client(api_key, api_base):
        created.append({"api_key": api_key, "api_base": api_base})

        class _Models:
            @staticmethod
            def list():
                class _Row:
                    def __init__(self, id):
                        self.id = id

                class _Page(list):
                    @property
                    def data(self):
                        return list(self)

                return _Page([_Row("m1"), _Row("m2")])

        class _Client:
            @property
            def models(self):
                return _Models()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Client(), []

    monkeypatch.setattr(server, "create_model_client", fake_client)
    monkeypatch.setattr("book_maker.translator.ChatGPTAPI", StubTranslator)
    StubTranslator.calls.clear()
    r = asyncio.run(server.test_connection(server.TestConnPayload(
        api_base="https://api.example.com/v1", api_key=KEY, api_style="openai",
        model_name="m1")))
    assert r["ok"] is True
    assert "2 个模型" in r["text"]
    assert StubTranslator.calls == []                       # 零 completion
    assert created[0]["api_key"] == KEY
    assert created[0]["api_base"] == "https://api.example.com/v1"


# ---------------------------------------------------------------------------
# /api/model/verify：anthropic 风格两阶段（列表 GET + 唯一一次小 completion）
# ---------------------------------------------------------------------------

def test_verify_anthropic_two_stages(monkeypatch):
    created = []
    completions = []
    models_calls = []

    def fake_anthropic_client(api_key, api_base):
        created.append({"api_key": api_key, "api_base": api_base})

        class _Client:
            def __init__(self):
                self.calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            class _Messages:
                @staticmethod
                def create(**kw):
                    completions.append(kw)

                    class _Blk:
                        type = "text"
                        text = "ANTH-TRANSLATE"

                    class _Result:
                        content = [_Blk()]

                    return _Result()

            @property
            def messages(self):
                return self._Messages

        return _Client(), []

    monkeypatch.setattr(server, "create_anthropic_client", fake_anthropic_client)
    monkeypatch.setattr(server, "fetch_anthropic_model_ids",
                        lambda key, base: (["claude-3-haiku", "claude-3-5"],
                                           ["降级直连测试告警"]))
    r = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="https://proxy.example.com/anthropic",
        model_name="claude-3-5", api_style="anthropic")))
    assert r["ok"] is True
    assert r["api_style"] == "anthropic"
    assert r["stages"]["models"]["ok"] is True
    assert r["stages"]["models"]["count"] == 2
    assert r["stages"]["translate"]["ok"] is True
    assert r["result_text"] == "ANTH-TRANSLATE"
    assert len(created) == 1                  # 只有试译阶段构建 SDK 客户端
    assert created[0]["api_key"] == KEY
    assert len(completions) == 1              # 配额纪律：唯一一次 completion
    assert completions[0]["max_tokens"] == 128
    assert "claude-3-5" in str(completions[0]["model"])
    assert r["warnings"] == ["降级直连测试告警"]
    assert KEY not in json.dumps(r, ensure_ascii=False)


def test_verify_openai_style_reports_openai(monkeypatch):
    def fake_client(api_key, api_base):
        class _Models:
            @staticmethod
            def list():
                class _Row:
                    def __init__(self, id):
                        self.id = id
                return [_Row("m1")]

        class _Completions:
            @staticmethod
            def create(**kw):
                class _Msg:
                    content = "STUB"
                class _Choice:
                    message = _Msg()
                class _Result:
                    choices = [_Choice()]
                return _Result()

        class _Client:
            chat = type("_Chat", (), {"completions": _Completions})

            @property
            def models(self):
                return _Models()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Client(), []

    monkeypatch.setattr(server, "create_model_client", fake_client)
    r = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="https://api.example.com/v1", model_name="m1")))
    assert r["ok"] is True
    assert r["api_style"] == "openai"


# ---------------------------------------------------------------------------
# /api/info 的 calibre 探测
# ---------------------------------------------------------------------------

def test_info_includes_calibre(monkeypatch):
    monkeypatch.setattr(server, "_calibre_probe", lambda: {"available": True, "version": "7.16"})
    out = asyncio.run(server.info())
    assert out["calibre"] == {"available": True, "version": "7.16"}
    assert out["runs_dir"] == str(server.RUNS_DIR)
    assert out["local_open_reason"] == server.local_open_state()["reason"]


def test_calibre_probe_missing_binary(monkeypatch):
    monkeypatch.setattr(server.shutil, "which", lambda name: None)
    server._calibre_probe.cache_clear()
    try:
        assert server._calibre_probe() == {"available": False, "version": None}
    finally:
        server._calibre_probe.cache_clear()


def test_calibre_probe_parses_version(monkeypatch):
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/ebook-convert")

    def fake_run(cmd, **kw):
        assert cmd == ["/usr/bin/ebook-convert", "--version"]
        return subprocess.CompletedProcess(cmd, 0, stdout="ebook-convert (calibre 7.16)\n",
                                           stderr="")

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    server._calibre_probe.cache_clear()
    try:
        out = server._calibre_probe()
        assert out == {"available": True, "version": "7.16"}
    finally:
        server._calibre_probe.cache_clear()
