"""webui/server.py 新增接口的离线测试：模型验证 / 成品定位与本机打开 / 时区。

纪律（与 test_doc_api.py 相同）：
* 不用 TestClient 起整个 webui app（会拉起 scheduler、依赖 dist）——直接调用路由函数；
* 不发任何真实网络请求：openai.OpenAI 与 ChatGPTAPI 都用 stub 替换；
* “本机打开”用 stub 打开器记录参数，绝不真弹文件管理器。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.responses import FileResponse

from webui import server

KEY = "sk-test-0123456789abcdef"

_PROXY_ENV_VARS = (
    "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
    "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy",
)


@pytest.fixture(autouse=True)
def isolated_config_and_env(tmp_path, monkeypatch):
    """本文件所有用例的全局隔离：
    * CONFIG_PATH 指向 tmp 空配置——绝不读取用户真实 config.json（含真实密钥/端点，
      掩码回落等逻辑一旦读到就会拿真实 api_base 发真实网络请求）；
    * 清掉代理环境变量——构造 httpx transport 不受本机代理设置影响，行为确定；
    * server.LOG 换成隔离 Logger（NullHandler、不向上传播）——导入 server 模块时
      setup_logging() 会把 RotatingFileHandler 挂到共享的 webui/logs/server.log，
      与常驻 WebUI 进程并发写/轮转同一文件，曾在 stage 异常路径的 LOG.warning
      上卡死测试；隔离后测试进程零文件 I/O，绝不触碰生产日志。"""
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    for name in _PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    isolated_log = logging.Logger("webui.isolated", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)


class NullClient:
    """`with client:` 的空实现（verify_model 的两阶段都包在 with 里）。"""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ---------------------------------------------------------------------------
# /api/model/verify
# ---------------------------------------------------------------------------

class StubTranslator:
    calls: list[dict] = []

    def __init__(self, key, language, api_base=None, translation_profile="standard", **kw):
        self.key = key
        self.language = language
        self.api_base = api_base
        self.translation_profile = translation_profile
        self.model = None
        self.openai_client = NullClient()  # verify_model 会 `with t.openai_client:`
        StubTranslator.calls.append({"key": key, "api_base": api_base,
                                     "profile": translation_profile})

    def set_gpt35_models(self, ollama_model=None, **kw):
        self.model = ollama_model

    def translate(self, text, *a, **kw):
        return "STUB:" + text

    def create_messages(self, text, *a, **kw):
        return [{"role": "user", "content": text}]


class _StubCompletion:
    def __init__(self):
        class _Msg:
            content = "STUB-TRANSLATE"

        class _Choice:
            message = _Msg()

        self.choices = [_Choice()]


class _StubChat:
    class completions:
        @staticmethod
        def create(**kw):
            return _StubCompletion()


class FailOpenAI:
    chat = _StubChat

    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    class _Models:
        def list(self):
            raise RuntimeError(f"upstream refused (key={KEY})")

    @property
    def models(self):
        return self._Models()


class OkOpenAI(FailOpenAI):
    class _Models:
        def list(self):
            class _Row:
                def __init__(self, id):
                    self.id = id

            return [_Row("b-model"), _Row("a-model")]

    @property
    def models(self):
        return self._Models()


@pytest.fixture
def route_stubs(monkeypatch):
    monkeypatch.setattr("book_maker.translator.ChatGPTAPI", StubTranslator)
    StubTranslator.calls.clear()


def test_verify_models_fail_does_not_block_translate(monkeypatch):
    # 两阶段全部走 verify_model 的模块级工厂边界注入：
    # * create_model_client → 计数替身（models 探测 ok=False，试译 ok=True）；
    # * create_verify_translator → StubTranslator（不再触发 book_maker 真实导入链）。
    # executor 线程里只剩纯 Python 调用，不可能阻塞；asyncio.run 收尾的
    # shutdown_default_executor 因此不可能永久 join，created/计数断言必达。
    created = []          # client 工厂每次调用（应为 2：探测 + 试译）
    probe_calls = []      # fake 客户端 chat.completions.create 每次调用
    translator_inits = []  # 翻译器工厂每次构造
    message_calls = []    # translator.create_messages 每次调用

    def fake_create_model_client(api_key, api_base):
        created.append({"api_key": api_key, "api_base": api_base})

        class _Models:
            @staticmethod
            def list():
                raise RuntimeError(f"upstream refused (key={KEY})")

        class _Completions:
            @staticmethod
            def create(**kw):
                probe_calls.append(kw)
                return _StubCompletion()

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

    def fake_translator_factory(api_key, lang_name, api_base,
                                translation_profile, source_language):
        t = StubTranslator(api_key, lang_name, api_base=api_base,
                           translation_profile=translation_profile,
                           source_language=source_language)
        translator_inits.append({"key": t.key, "api_base": t.api_base})
        orig_create_messages = t.create_messages

        def counted_create_messages(text, *a, **kw):
            message_calls.append(text)
            return orig_create_messages(text, *a, **kw)

        t.create_messages = counted_create_messages
        return t

    monkeypatch.setattr(server, "create_model_client", fake_create_model_client)
    monkeypatch.setattr(server, "create_verify_translator", fake_translator_factory)
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="http://127.0.0.1:9/v1", model_name="m1",
        language="zh-hans", translation_profile="standard")))

    assert len(created) == 2               # models 探测与试译各建一次客户端
    assert created[0] == {"api_key": KEY, "api_base": "http://127.0.0.1:9/v1"}
    assert created[1] == created[0]        # 第二次调用确已发生且参数一致
    assert len(translator_inits) == 1      # 试译阶段恰好构造一次翻译器
    assert translator_inits[0]["key"] == KEY
    assert translator_inits[0]["api_base"] == "http://127.0.0.1:9/v1"
    assert len(message_calls) == 1 and message_calls[0] == result["source_text"]
    assert len(probe_calls) == 1 and probe_calls[0]["model"] == "m1"
    assert result["ok"] is True            # 试译成功即整体成功
    assert result["model_list_ok"] is False
    assert result["translate_ok"] is True
    assert result["stages"]["models"]["ok"] is False
    assert result["stages"]["translate"]["ok"] is True
    assert result["stages"]["models"]["error"] and KEY not in result["stages"]["models"]["error"]
    assert "****" in result["stages"]["models"]["error"]
    assert result["result_text"] == "STUB-TRANSLATE"
    assert result["language"] != "zh-hans"  # 返回可读语言名
    assert result["source_text"]
    assert StubTranslator.calls[-1]["key"] == KEY
    assert StubTranslator.calls[-1]["api_base"] == "http://127.0.0.1:9/v1"


def test_verify_models_ok_and_translate_fail(route_stubs, monkeypatch):
    class BrokenOpenAI(OkOpenAI):
        class _BrokenChat:
            class completions:
                @staticmethod
                def create(**kw):
                    raise RuntimeError("boom")

        chat = _BrokenChat

    monkeypatch.setattr("openai.OpenAI", BrokenOpenAI)
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, model_name="m1")))

    assert result["ok"] is False
    assert result["model_list_ok"] is True
    assert result["stages"]["models"]["models"] == ["a-model", "b-model"]  # 已排序
    assert result["stages"]["translate"]["error"] and "boom" in result["stages"]["translate"]["error"]


def test_verify_masked_key_falls_back_to_config(route_stubs, monkeypatch, tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"api_key": KEY}), encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr("openai.OpenAI", OkOpenAI)
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(api_key="****cdef", model_name="m1")))
    assert result["ok"] is True
    assert StubTranslator.calls[-1]["key"] == KEY  # 掩码回落到 config.json 里的真实 Key
    assert result["stages"]["models"]["count"] == 2


# ---------------------------------------------------------------------------
# /api/model/verify Anthropic 兼容分支：内容块 text=None / 缺失时不得抛
# TypeError（join 只收 str 文本；全部无文本 → RuntimeError("模型没有返回可用译文")）。
# create_anthropic_client / fetch_anthropic_model_ids 整体替换，零网络零真实配置。
# ---------------------------------------------------------------------------

def _install_anthropic_stubs(monkeypatch, blocks, create_calls):
    def fake_create_anthropic_client(api_key, api_base):
        class _Messages:
            @staticmethod
            def create(**kw):
                create_calls.append(kw)
                return types.SimpleNamespace(content=blocks)

        class _Client:
            messages = _Messages()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Client(), []

    monkeypatch.setattr(server, "create_anthropic_client", fake_create_anthropic_client)
    monkeypatch.setattr(server, "fetch_anthropic_model_ids",
                        lambda api_key, api_base: (["glm-5.3-flash"], []))


def _run_anthropic_verify():
    return asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base="https://open.bigmodel.cn/api/anthropic",
        model_name="glm-5.3-flash", api_style="anthropic",
        sample_text="Hello.", language="zh-hans")))


def test_verify_anthropic_mixed_blocks_joins_only_str_text(monkeypatch):
    create_calls = []
    _install_anthropic_stubs(monkeypatch, [
        types.SimpleNamespace(type="text", text=None),      # text=None 的块
        types.SimpleNamespace(type="text", text="你好。"),   # 有效文本块
        types.SimpleNamespace(type="tool_use"),             # 完全缺失 text 的块
    ], create_calls)

    result = _run_anthropic_verify()

    assert result["ok"] is True
    assert result["model_list_ok"] is True
    assert result["translate_ok"] is True
    assert result["stages"]["models"]["models"] == ["glm-5.3-flash"]
    assert result["stages"]["translate"]["text"] == "你好。"
    assert result["result_text"] == "你好。"
    assert len(create_calls) == 1
    assert create_calls[0]["model"] == "glm-5.3-flash"
    assert "Hello." in create_calls[0]["messages"][0]["content"]


def test_verify_anthropic_all_blocks_without_text_reports_no_translation(monkeypatch):
    create_calls = []
    _install_anthropic_stubs(monkeypatch, [
        types.SimpleNamespace(type="text", text=None),
        types.SimpleNamespace(type="tool_use"),
    ], create_calls)

    result = _run_anthropic_verify()

    assert result["ok"] is False
    assert result["model_list_ok"] is True
    assert result["translate_ok"] is False
    assert result["stages"]["translate"]["text"] is None
    assert "模型没有返回可用译文" in result["stages"]["translate"]["error"]
    assert KEY not in result["stages"]["translate"]["error"]


# ---------------------------------------------------------------------------
# /api/model/verify 响应里的 api_base 只能是展示版（safe_api_base），
# 真实请求仍用原始值——userinfo / 敏感 query / fragment 绝不回显给 UI
# ---------------------------------------------------------------------------

def test_safe_api_base_display_strips_credentials_query_fragment():
    assert server.safe_api_base(
        "http://alice:hunter2@127.0.0.1:9/v1?token=abc123&api-version=2024-02-01#frag"
    ) == "http://127.0.0.1:9/v1?api-version=2024-02-01"
    assert server.safe_api_base("socks5://u:p@h:1080") == "socks5://h:1080"
    assert server.safe_api_base("https://api.openai.com/v1") == "https://api.openai.com/v1"
    assert server.safe_api_base("127.0.0.1:8724/v1") == "127.0.0.1:8724/v1"  # 无 scheme 原样保留
    assert server.safe_api_base("") == ""
    assert server.safe_api_base("http://h:bad-port/v1").startswith("(")  # 解析失败 → 打码


def test_verify_response_api_base_safe_but_request_uses_original(route_stubs, monkeypatch):
    captured = {}

    class CapturingOpenAI(OkOpenAI):
        def __init__(self, **kw):
            captured["base_url"] = kw.get("base_url")

    monkeypatch.setattr("openai.OpenAI", CapturingOpenAI)
    raw = "http://alice:hunter2@127.0.0.1:9/v1?token=abc123&api-version=2024-02-01#frag"
    result = asyncio.run(server.verify_model(server.VerifyModelPayload(
        api_key=KEY, api_base=raw, model_name="m1")))
    shown = result["api_base"]
    for leak in ("alice", "hunter2", "abc123", "frag", "@"):
        assert leak not in shown, shown
    assert shown.startswith("http://127.0.0.1:9/v1")
    assert "api-version=2024-02-01" in shown  # 普通 query 保留
    assert captured["base_url"] == raw        # 真实请求仍用原始 api_base
    # stages 错误文案同样不得携带 userinfo（_scrub_error 复用同一清理）
    blob = json.dumps(result, ensure_ascii=False)
    assert "alice" not in blob and "hunter2" not in blob and "abc123" not in blob


# ---------------------------------------------------------------------------
# 成品定位 / 本机打开
# ---------------------------------------------------------------------------

@pytest.fixture
def books(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BOOKS_DIR", tmp_path)
    (tmp_path / "book_bilingual.epub").write_bytes(b"x")
    (tmp_path / "book.epub").write_bytes(b"x")
    return tmp_path


def test_translation_output_location(books):
    r = asyncio.run(server.outputs_location(kind="translation", name="book_bilingual.epub"))
    assert r["ok"] and r["dir"] == str(books) and r["name"] == "book_bilingual.epub"
    assert "local_open" in r and "local_open_reason" in r

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="translation", name="book.epub"))  # 不是成品命名
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="translation", name="ghost_bilingual.epub"))
    assert e.value.status_code == 404


def test_doc_output_location_requires_subsystem(books, monkeypatch):
    monkeypatch.setattr(server, "doc_router", None)
    monkeypatch.setattr(server, "DOCTASK", None)
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="doc", doc_id="d", fmt="epub"))
    assert e.value.status_code == 503


def test_doc_output_location_from_registry(tmp_path, monkeypatch):
    from document_processing import config as dp_config
    from document_processing import storage as dp_storage

    root = tmp_path / "doc_library"
    root.mkdir()
    monkeypatch.setenv("MOL_DOC_DIR", str(root))
    out = root / "job1" / "out" / "result.epub"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"epub")
    conn = dp_storage.open_db(dp_config.DocConfig().db_path())
    dp_storage.init_db(conn)
    dp_storage.create_document(conn, doc_id="fixture-doc", source_pdf=root / "src.pdf",
                               workdir=root / "fixture-doc", output_dir=out.parent)
    dp_storage.record_output(conn, document_id="fixture-doc", fmt="epub", path=out)
    conn.close()

    r = asyncio.run(server.outputs_location(kind="doc", doc_id="fixture-doc", fmt="epub"))
    assert r["dir"] == str(out.parent)

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="doc", doc_id="fixture-doc", fmt="azw3"))
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="doc", doc_id="../evil", fmt="epub"))
    assert e.value.status_code == 400


def test_doc_output_rejects_escape_path(tmp_path, monkeypatch):
    from document_processing import config as dp_config
    from document_processing import storage as dp_storage

    root = tmp_path / "doc_library"
    root.mkdir()
    monkeypatch.setenv("MOL_DOC_DIR", str(root))
    outside = tmp_path / "outside.epub"
    outside.write_bytes(b"x")
    conn = dp_storage.open_db(dp_config.DocConfig().db_path())
    dp_storage.init_db(conn)
    dp_storage.create_document(conn, doc_id="d1", source_pdf=root / "src.pdf",
                               workdir=root / "d1", output_dir=root / "d1" / "out")
    dp_storage.record_output(conn, document_id="d1", fmt="epub", path=outside)
    conn.close()

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="doc", doc_id="d1", fmt="epub"))
    assert e.value.status_code == 400


@pytest.fixture
def desktop(monkeypatch):
    """强制 auto 判定通过：回环 + 非容器 + 有桌面 + 有打开器。"""
    monkeypatch.setattr(server, "HOST", "127.0.0.1")
    monkeypatch.setattr(server, "_in_container", lambda: False)
    monkeypatch.setattr(server, "_has_desktop_session", lambda: True)
    monkeypatch.setattr(server, "_folder_opener", lambda: "/stub/xdg-open")
    monkeypatch.delenv(server.LOCAL_OPEN_ENV, raising=False)


class FakeRequest:
    """outputs_reveal 的 request 参数 stub（回环客户端 / 同源检查）。"""

    def __init__(self, host="127.0.0.1", hostname="127.0.0.1",
                 origin=None, base_url="http://127.0.0.1:8723/"):
        self.client = types.SimpleNamespace(host=host)
        self.url = types.SimpleNamespace(hostname=hostname)
        self.headers = {"origin": origin} if origin else {}
        self.base_url = base_url


REVEAL_PAYLOAD = lambda: server.RevealPayload(kind="translation", name="book_bilingual.epub")  # noqa: E731


def test_reveal_uses_fixed_argv_no_shell(books, desktop, monkeypatch):
    recorded = {}

    def fake_popen(args, **kw):
        recorded["args"] = args
        recorded["kw"] = kw
        class _P:
            pid = 1
        return _P()

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    r = asyncio.run(server.outputs_reveal(REVEAL_PAYLOAD(), FakeRequest()))
    assert r["ok"] and r["dir"] == str(books)
    args = recorded["args"]
    assert isinstance(args, list) and args[0] == "/stub/xdg-open"
    assert args[1] == str(books)
    assert recorded["kw"].get("shell") in (None, False)


def test_reveal_allows_same_origin_loopback(books, desktop, monkeypatch):
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: types.SimpleNamespace(pid=1))
    r = asyncio.run(server.outputs_reveal(
        REVEAL_PAYLOAD(),
        FakeRequest(origin="http://127.0.0.1:8723", base_url="http://127.0.0.1:8723/")))
    assert r["ok"] is True


def test_reveal_rejects_foreign_origin(books, desktop):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_reveal(
            REVEAL_PAYLOAD(),
            FakeRequest(origin="http://evil.example", base_url="http://127.0.0.1:8723/")))
    assert e.value.status_code == 403
    assert "只能从本机" in e.value.detail


def test_reveal_rejects_remote_client(books, desktop):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_reveal(REVEAL_PAYLOAD(), FakeRequest(host="192.168.1.8")))
    assert e.value.status_code == 403


def test_reveal_rejects_remote_url_host(books, desktop):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_reveal(
            REVEAL_PAYLOAD(),
            FakeRequest(host="127.0.0.1", hostname="192.168.1.8",
                        base_url="http://192.168.1.8:8723/")))
    assert e.value.status_code == 403


def test_reveal_disabled_by_env(books, desktop, monkeypatch):
    monkeypatch.setenv(server.LOCAL_OPEN_ENV, "0")
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_reveal(REVEAL_PAYLOAD(), FakeRequest()))
    assert e.value.status_code == 403
    assert "显式关闭" in e.value.detail


def test_reveal_disabled_on_remote_host(books, monkeypatch):
    monkeypatch.setattr(server, "HOST", "0.0.0.0")
    monkeypatch.delenv(server.LOCAL_OPEN_ENV, raising=False)
    monkeypatch.setattr(server, "_in_container", lambda: False)
    monkeypatch.setattr(server, "_has_desktop_session", lambda: True)
    monkeypatch.setattr(server, "_folder_opener", lambda: "/stub/xdg-open")
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_reveal(REVEAL_PAYLOAD(), FakeRequest()))
    assert e.value.status_code == 403
    assert "非回环" in e.value.detail


def test_reveal_disabled_in_container(books, monkeypatch):
    monkeypatch.setattr(server, "HOST", "127.0.0.1")
    monkeypatch.delenv(server.LOCAL_OPEN_ENV, raising=False)
    monkeypatch.setattr(server, "_in_container", lambda: True)
    monkeypatch.setattr(server, "_has_desktop_session", lambda: True)
    monkeypatch.setattr(server, "_folder_opener", lambda: "/stub/xdg-open")
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_reveal(REVEAL_PAYLOAD(), FakeRequest()))
    assert e.value.status_code == 403


def test_reveal_directory_opens_only_allowlisted_fixed_path(tmp_path, desktop, monkeypatch):
    target = tmp_path / "books"
    target.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", target)
    recorded = {}

    def fake_popen(args, **kw):
        recorded["args"] = args
        recorded["kw"] = kw
        return types.SimpleNamespace(pid=1)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    result = asyncio.run(server.reveal_directory(
        server.DirectoryRevealPayload(directory="books"), FakeRequest()))

    assert result == {"ok": True, "directory": "books", "path": str(target)}
    assert recorded["args"] == ["/stub/xdg-open", str(target)]
    assert recorded["kw"].get("shell") in (None, False)


# _folder_opener 解析回归（仅离线探测文件存在性，不启动任何 GUI/进程）----------

_FOLDER_OPENER_LINUX = pytest.mark.skipif(
    sys.platform != "linux",
    reason="Linux 专属打开器解析规则（darwin 走 open，Windows 走 explorer.exe）")


@_FOLDER_OPENER_LINUX
def test_posix_defpath_covers_system_bin_dirs():
    """opener 限定 os.defpath 的前提：默认路径必须覆盖 /bin 与 /usr/bin。"""
    assert "/bin" in os.defpath
    assert "/usr/bin" in os.defpath


@_FOLDER_OPENER_LINUX
def test_folder_opener_ignores_path_wrapper_and_picks_system_xdg_open(
        tmp_path, monkeypatch):
    """PATH 里存在同名用户包装器（如冒充 xdg-open 的 URL 捕获脚本）时，
    Linux opener 仍只解析 os.defpath（/bin:/usr/bin）里的系统程序。"""
    system_bin = tmp_path / "system-bin"
    system_bin.mkdir()
    fake_system = system_bin / "xdg-open"
    fake_system.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_system.chmod(0o755)
    user_bin = tmp_path / "user-bin"
    user_bin.mkdir()
    wrapper = user_bin / "xdg-open"
    wrapper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{user_bin}{os.pathsep}{system_bin}")
    monkeypatch.setattr(os, "defpath", str(system_bin))
    assert server._folder_opener() == str(fake_system)


@_FOLDER_OPENER_LINUX
def test_folder_opener_returns_none_without_system_opener(tmp_path, monkeypatch):
    """os.defpath 里没有 xdg-open 时返回 None；PATH 里的同名包装器不能补位。"""
    user_bin = tmp_path / "user-bin"
    user_bin.mkdir()
    wrapper = user_bin / "xdg-open"
    wrapper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    wrapper.chmod(0o755)
    empty_bin = tmp_path / "empty-system"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(user_bin))
    monkeypatch.setattr(os, "defpath", str(empty_bin))
    assert server._folder_opener() is None


def test_reveal_directory_rejects_unknown_path_and_remote_client(tmp_path, desktop, monkeypatch):
    target = tmp_path / "books"
    target.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", target)

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.reveal_directory(
            server.DirectoryRevealPayload(directory="../../etc"), FakeRequest()))
    assert e.value.status_code == 400

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.reveal_directory(
            server.DirectoryRevealPayload(directory="books"), FakeRequest(host="192.168.1.8")))
    assert e.value.status_code == 403


def test_reveal_directory_rejects_foreign_origin_and_disabled_local_open(tmp_path, desktop, monkeypatch):
    target = tmp_path / "books"
    target.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", target)

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.reveal_directory(
            server.DirectoryRevealPayload(directory="books"),
            FakeRequest(origin="http://evil.example")))
    assert e.value.status_code == 403

    monkeypatch.setenv(server.LOCAL_OPEN_ENV, "0")
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.reveal_directory(
            server.DirectoryRevealPayload(directory="books"), FakeRequest()))
    assert e.value.status_code == 403


# ---------------------------------------------------------------------------
# 成品命名口径：_bilingual / _bilingual_temp / _bilingual_preview 才算成品
# ---------------------------------------------------------------------------

def test_translation_output_accepts_all_editions(books):
    for suffix in ("", "_temp", "_preview"):
        name = f"book_bilingual{suffix}.epub"
        (books / name).write_bytes(b"x")
        r = asyncio.run(server.outputs_location(kind="translation", name=name))
        assert r["ok"] and r["name"] == name

    layout_name = "book_bilingual_layout_a1b2c3d4e5f6.epub"
    (books / layout_name).write_bytes(b"layout")
    r = asyncio.run(server.outputs_location(kind="translation", name=layout_name))
    assert r["ok"] and r["name"] == layout_name

    # 大写扩展名按小写口径接受
    (books / "upper_bilingual.EPUB").write_bytes(b"x")
    r = asyncio.run(server.outputs_location(kind="translation", name="upper_bilingual.EPUB"))
    assert r["ok"] is True


def test_translation_output_rejects_non_output_names(books):
    for bad in ("book.epub", "plain.epub", "book_bilingual.docx"):
        with pytest.raises(HTTPException) as e:
            asyncio.run(server.outputs_location(kind="translation", name=bad))
        assert e.value.status_code == 400


def test_output_location_unknown_kind(books):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="bogus", name="book_bilingual.epub"))
    assert e.value.status_code == 400


# ---------------------------------------------------------------------------
# 导出旁支成品定位：/api/outputs/export 产出的全部 EXPORT_FORMATS 成品（含
# Kindle azw3/mobi 与 pdf）都必须能定位（真实缺口回归：8723 上
# *_bilingual_zh-hans.azw3 曾 400）；源输入白名单 SUPPORTED_EXT 保持不变
# ---------------------------------------------------------------------------

def test_kindle_bilingual_outputs_are_locatable(books):
    """正本命名、语言变体、排版版本的 Kindle 旁支成品都能定位。"""
    for name in ("book_bilingual.azw3", "book_bilingual.mobi",
                 "book_bilingual_zh-hans.azw3",
                 "book_bilingual_layout_a1b2c3d4e5f6.azw3"):
        (books / name).write_bytes(b"x")
        r = asyncio.run(server.outputs_location(kind="translation", name=name))
        assert r["ok"] is True
        assert r["name"] == name and r["dir"] == str(books)


def test_non_bilingual_azw3_still_rejected(books):
    # 文件真实存在，唯一拒绝原因是不符合双语成品命名
    (books / "book.azw3").write_bytes(b"x")
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="translation", name="book.azw3"))
    assert e.value.status_code == 400


def test_missing_bilingual_azw3_still_404(books):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="translation", name="book_bilingual.azw3"))
    assert e.value.status_code == 404


def test_supported_ext_keeps_source_input_policy():
    """SUPPORTED_EXT 仍不含任何导出格式（上传 / task/start / 调度队列的源输入
    口径未变）；TRANSLATION_OUTPUT_EXT 只做超集扩展，恒等于
    SUPPORTED_EXT ∪ set(EXPORT_FORMATS)，仅用于成品定位守卫。"""
    assert server.SUPPORTED_EXT == {"epub", "txt", "srt"}
    assert server.EXPORT_FORMATS == ("pdf", "mobi", "azw3", "epub", "txt")
    assert server.SUPPORTED_EXT <= server.TRANSLATION_OUTPUT_EXT
    assert set(server.EXPORT_FORMATS) <= server.TRANSLATION_OUTPUT_EXT
    assert server.TRANSLATION_OUTPUT_EXT == (
        server.SUPPORTED_EXT | set(server.EXPORT_FORMATS))
    # 定位集合相对源输入口径的增量，恰为导出专属格式（epub/txt 本就重叠）
    assert server.TRANSLATION_OUTPUT_EXT - server.SUPPORTED_EXT == {
        "pdf", "azw3", "mobi"}


def test_pdf_bilingual_outputs_are_locatable(books):
    """真实存在的 *_bilingual.pdf 与排版版 pdf 都能定位（pdf 属于
    EXPORT_FORMATS，定位覆盖必须含全部导出格式）。"""
    for name in ("book_bilingual.pdf", "book_bilingual_layout_a1b2c3d4e5f6.pdf"):
        (books / name).write_bytes(b"x")
        r = asyncio.run(server.outputs_location(kind="translation", name=name))
        assert r["ok"] is True
        assert r["name"] == name and r["dir"] == str(books)


def test_non_bilingual_pdf_still_rejected(books):
    # 文件真实存在，唯一拒绝原因是不符合双语成品命名
    (books / "book.pdf").write_bytes(b"x")
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="translation", name="book.pdf"))
    assert e.value.status_code == 400


def test_missing_bilingual_pdf_still_404(books):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.outputs_location(kind="translation", name="ghost_bilingual.pdf"))
    assert e.value.status_code == 404


def test_reveal_inherits_kindle_output_location(books, desktop, monkeypatch):
    """reveal 路由与 location 共用 _resolve_output：Kindle 旁支成品经同一守卫
    解析后交给 stub Popen，绝不启动真实打开器。"""
    (books / "book_bilingual.azw3").write_bytes(b"x")
    recorded = {}

    def fake_popen(args, **kw):
        recorded["args"] = args
        recorded["kw"] = kw
        return types.SimpleNamespace(pid=1)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    r = asyncio.run(server.outputs_reveal(
        server.RevealPayload(kind="translation", name="book_bilingual.azw3"),
        FakeRequest()))
    assert r["ok"] is True and r["dir"] == str(books)
    assert recorded["args"][0] == "/stub/xdg-open"
    assert recorded["args"][1] == str(books)
    assert recorded["kw"].get("shell") in (None, False)


def test_download_serves_azw3_from_books_dir(books):
    """/api/download 对 AZW3 成品同样走 safe_book_path 书库限定 + FileResponse，
    与 reveal 无任何耦合（不弹文件管理器）。"""
    (books / "book_bilingual.azw3").write_bytes(b"x")
    resp = asyncio.run(server.download(name="book_bilingual.azw3"))
    assert isinstance(resp, FileResponse)
    assert Path(resp.path).resolve() == (books / "book_bilingual.azw3").resolve()
    assert resp.filename == "book_bilingual.azw3"
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.download(name="ghost_bilingual.azw3"))
    assert e.value.status_code == 404


# ---------------------------------------------------------------------------
# 调度状态带服务器时区；翻译策略校验措辞
# ---------------------------------------------------------------------------

def test_schedule_status_has_timezone(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    sched = server.ScheduleManager()
    st = sched.status()
    assert st["timezone"]["label"] and "UTC" in st["timezone"]["label"]


def test_task_start_rejects_unknown_strategy():
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.task_start(
            server.StartPayload(book="whatever.epub", translation_profile="bogus")))
    assert e.value.status_code == 400
    assert "翻译策略" in e.value.detail


def test_server_timezone_shape():
    tz = server.server_timezone()
    assert set(tz) == {"name", "offset", "label"}
    assert tz["offset"][0] in "+-"
