"""双配置（云端 / 本地推理来源）与源语言的离线测试。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不起整个 webui app —— 直接调用路由函数 / 工具函数；
* 不发任何真实网络请求：ChatGPTAPI 用 stub 替换，仅检查构造参数与提示模板；
* config.json / local_model.json / 调度档全部落在 tmp_path，绝不碰真实用户数据。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime as RealDatetime
from pathlib import Path

import pytest
from fastapi import HTTPException

from webui import server

CLOUD_KEY = "sk-cloud-0123456789abcdef"
LOCAL_PORT_BASE = "http://127.0.0.1:8724/v1"


# ---------------------------------------------------------------------------
# 环境脚手架
# ---------------------------------------------------------------------------

def write_config(tmp_path: Path, cfg: dict) -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


@pytest.fixture
def cloud_env(tmp_path, monkeypatch):
    """标准云端环境：config.json 带 Key；本地模型未配置。"""
    cfg_path = write_config(tmp_path, {
        "model": "chatgptapi", "api_base": "https://api.example.com/v1",
        "model_name": "gpt-4o-mini", "api_key": CLOUD_KEY, "language": "zh-hans",
    })
    monkeypatch.setattr(server, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local_model.json")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    return cfg_path


@pytest.fixture
def local_env(tmp_path, monkeypatch):
    """本地模型环境：local_model.json + 活动端口注入；云端 config 只有旧 Key。"""
    cfg_path = write_config(tmp_path, {"api_key": CLOUD_KEY, "language": "zh-hans"})
    lm = tmp_path / "local_model.json"
    lm.write_text(json.dumps({
        "schema": "mollibrary-local-model-v1", "enabled": True,
        "api_base": "http://127.0.0.1:9999/v1", "model": "hymt2-local",
        "device_label": "stub-gpu", "verified": {"at": "2026-11-27 20:00:00"},
    }), encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", lm)
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", LOCAL_PORT_BASE)

    async def _stub_local_ready(api_base, model_name=""):
        return {"ok": True, "api_base": api_base, "models": [model_name or "hymt2-local"]}

    # 本文件为纯离线 profile 解析测试（不启真服务）；真实健康门禁由 test_runtime_power.py 验证
    monkeypatch.setattr(server, "ensure_local_service_ready", _stub_local_ready)
    return lm


class FakeTask:
    def __init__(self):
        self.starts: list[dict] = []

    async def start(self, payload, resume=None, on_complete=None):
        self.starts.append({"payload": payload, "resume": resume})
        return {"state": "running"}


@pytest.fixture
def fake_task(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "TASK", FakeTask())
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path / "runs")
    (tmp_path / "runs").mkdir()
    (tmp_path / "books").mkdir()
    (tmp_path / "books" / "book.epub").write_bytes(b"x")
    monkeypatch.setattr(server, "BOOKS_DIR", tmp_path / "books")
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last_task.json")
    return server.TASK


# ---------------------------------------------------------------------------
# 本地模型实时状态 / profile 解析
# ---------------------------------------------------------------------------

def test_local_state_prefers_active_env_port(local_env, monkeypatch):
    st = server.local_model_state()
    assert st["available"] and st["active"]
    assert st["api_base"] == LOCAL_PORT_BASE  # 活动端口优先，不用旧快照 9999
    assert st["model_name"] == "hymt2-local"


def test_local_state_falls_back_to_contract_file(local_env, monkeypatch):
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    st = server.local_model_state()
    assert st["available"] and not st["active"]
    assert st["api_base"] == "http://127.0.0.1:9999/v1"


def test_local_state_empty_when_not_configured(cloud_env, monkeypatch):
    st = server.local_model_state()
    assert st["available"] is False and st["active"] is False


def test_resolve_profile_cloud_reads_config(cloud_env):
    r = server.resolve_model_profile("cloud")
    assert r == {"api_base": "https://api.example.com/v1", "model_name": "gpt-4o-mini",
                 "api_key": CLOUD_KEY, "model_source": "cloud"}


def test_resolve_profile_local_uses_live_port(local_env):
    r = server.resolve_model_profile("local")
    assert r["api_base"] == LOCAL_PORT_BASE
    assert r["model_name"] == "hymt2-local"
    assert r["api_key"] == "local"  # 占位，绝不是云端密钥


def test_resolve_profile_local_unavailable_raises(cloud_env):
    with pytest.raises(HTTPException) as e:
        server.resolve_model_profile("local")
    assert e.value.status_code == 400


def test_resolve_profile_rejects_unknown(cloud_env):
    with pytest.raises(HTTPException) as e:
        server.resolve_model_profile("ollama")
    assert e.value.status_code == 400


# ---------------------------------------------------------------------------
# /api/config：旧数据迁移 / 掩码 / 双配置写入
# ---------------------------------------------------------------------------

def test_get_config_migrates_legacy_local_flat_config(tmp_path, monkeypatch):
    """旧版「填入本机模型」把本地端点写进平铺字段：推断为 local，但绝不改写文件。"""
    cfg_path = write_config(tmp_path, {
        "api_base": LOCAL_PORT_BASE, "model_name": "hymt2-local",
        "translation_profile": "hymt_fast",  # 旧版把 key 清掉后的典型残留
    })
    monkeypatch.setattr(server, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "none.json")
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", LOCAL_PORT_BASE)
    out = asyncio.run(server.get_config())
    assert out["model_source"] == "local"
    assert out["cloud"]["api_base"] == LOCAL_PORT_BASE  # 如实展示，由 UI 提示迁移
    assert out["api_key"] == "" and out["cloud"]["api_key_set"] is False
    assert out["local"]["api_base"] == LOCAL_PORT_BASE
    # 只读迁移：文件未被改动
    assert json.loads(cfg_path.read_text(encoding="utf-8")) == {
        "api_base": LOCAL_PORT_BASE, "model_name": "hymt2-local",
        "translation_profile": "hymt_fast",
    }


def test_get_config_masks_cloud_key_never_plaintext(cloud_env):
    out = asyncio.run(server.get_config())
    assert out["api_key"] == "****cdef"
    assert out["cloud"]["api_key"] == "****cdef"
    assert out["cloud"]["api_key_set"] is True
    assert CLOUD_KEY not in json.dumps(out)
    assert out["model_source"] == "cloud"


def test_get_config_respects_explicit_model_source(tmp_path, monkeypatch):
    cfg_path = write_config(tmp_path, {"api_base": "https://api.example.com/v1",
                                       "model_name": "hymt2-local", "model_source": "cloud"})
    monkeypatch.setattr(server, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "none.json")
    assert asyncio.run(server.get_config())["model_source"] == "cloud"


def test_put_config_source_switch_does_not_touch_cloud(cloud_env):
    out = asyncio.run(server.put_config({"model_source": "local"}))
    assert out["model_source"] == "local"
    assert out["cloud"]["api_base"] == "https://api.example.com/v1"
    assert out["cloud"]["api_key_set"] is True  # 密钥未被切换清掉
    on_disk = json.loads(cloud_env.read_text(encoding="utf-8"))
    assert on_disk["api_key"] == CLOUD_KEY and on_disk["model_source"] == "local"


def test_put_config_saves_cloud_profile_independently(cloud_env):
    out = asyncio.run(server.put_config({"cloud": {
        "api_base": "https://api.deepseek.com/v1", "model_name": "deepseek-chat",
        "api_key": "sk-new-key-abcdef123456"}}))
    assert out["cloud"]["api_base"] == "https://api.deepseek.com/v1"
    assert out["cloud"]["api_key"] == "****3456"
    on_disk = json.loads(cloud_env.read_text(encoding="utf-8"))
    assert on_disk["api_key"] == "sk-new-key-abcdef123456"


def test_put_config_masked_key_keeps_existing(cloud_env):
    asyncio.run(server.put_config({"cloud": {"api_base": "https://x.example/v1",
                                             "model_name": "m", "api_key": "****cdef"}}))
    on_disk = json.loads(cloud_env.read_text(encoding="utf-8"))
    assert on_disk["api_key"] == CLOUD_KEY


def test_put_config_empty_key_deletes(cloud_env):
    asyncio.run(server.put_config({"cloud": {"api_key": ""}}))
    on_disk = json.loads(cloud_env.read_text(encoding="utf-8"))
    assert "api_key" not in on_disk


def test_put_config_rejects_bad_source(cloud_env):
    with pytest.raises(HTTPException):
        asyncio.run(server.put_config({"model_source": "hybrid"}))


def test_put_config_legacy_flat_style_still_works(tmp_path, monkeypatch):
    """旧客户端按平铺字段保存：继续可读、可迁移。"""
    cfg_path = write_config(tmp_path, {})
    monkeypatch.setattr(server, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "none.json")
    asyncio.run(server.put_config({"api_base": "https://api.example.com/v1",
                                   "model_name": "m1", "api_key": "sk-flat-abcdef123456",
                                   "language": "ja"}))
    on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert on_disk["api_key"] == "sk-flat-abcdef123456"
    assert on_disk["language"] == "ja"
    out = asyncio.run(server.get_config())
    assert out["model_source"] == "cloud"
    assert out["cloud"]["api_key"] == "****3456"


def test_put_config_source_language_validated(cloud_env):
    """源语言只接受 auto / LANGUAGES 代码；空值归一为 auto，非法值 400 不落盘。"""
    asyncio.run(server.put_config({"source_language": "en"}))
    assert json.loads(cloud_env.read_text(encoding="utf-8"))["source_language"] == "en"

    # 空值 / None 归一为 auto
    asyncio.run(server.put_config({"source_language": ""}))
    assert json.loads(cloud_env.read_text(encoding="utf-8"))["source_language"] == "auto"
    asyncio.run(server.put_config({"source_language": None}))
    assert json.loads(cloud_env.read_text(encoding="utf-8"))["source_language"] == "auto"

    # 非法值 400，文件保持上一次合法状态
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.put_config({"source_language": "tlh"}))
    assert e.value.status_code == 400
    assert json.loads(cloud_env.read_text(encoding="utf-8"))["source_language"] == "auto"


# ---------------------------------------------------------------------------
# 任务启动：按来源解析 payload / 源语言校验 / 密钥不落盘
# ---------------------------------------------------------------------------

def test_task_start_local_resolves_live_profile(local_env, fake_task):
    r = asyncio.run(server.task_start(server.StartPayload(
        book="book.epub", model_source="local", source_language="auto",
        translation_profile="hymt_fast")))
    assert r["state"] == "running"
    payload = fake_task.starts[-1]["payload"]
    assert payload["api_base"] == LOCAL_PORT_BASE  # 实时端口，非快照
    assert payload["model_name"] == "hymt2-local"
    assert payload["api_key"] == "local"
    assert payload["model_source"] == "local"
    assert payload["source_language"] == "auto"


def test_task_start_local_ignores_passed_cloud_fields(local_env, fake_task):
    asyncio.run(server.task_start(server.StartPayload(
        book="book.epub", model_source="local",
        api_base="https://api.example.com/v1", api_key=CLOUD_KEY)))
    payload = fake_task.starts[-1]["payload"]
    assert payload["api_base"] == LOCAL_PORT_BASE
    assert payload["api_key"] == "local"  # 云端密钥绝不混进本地任务


def test_task_start_cloud_masked_key_falls_back_to_cloud_profile(cloud_env, fake_task):
    asyncio.run(server.task_start(server.StartPayload(
        book="book.epub", model_source="cloud", api_key="****cdef")))
    payload = fake_task.starts[-1]["payload"]
    assert payload["api_key"] == CLOUD_KEY
    assert payload["api_base"] == "https://api.example.com/v1"


def test_task_start_cloud_without_key_rejected(cloud_env, fake_task):
    cloud_env.write_text(json.dumps({"language": "zh-hans"}), encoding="utf-8")  # 清掉 Key
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.task_start(server.StartPayload(book="book.epub", model_source="cloud")))
    assert e.value.status_code == 400
    assert fake_task.starts == []


class FakeProc:
    """TaskManager.start 的最小子进程替身：stdout 立即 EOF，退出码 0。"""

    def __init__(self):
        self.pid = 4321
        self.stdout = self

    def readline(self):
        return ""

    def wait(self):
        return 0

    def poll(self):
        return 0


def test_task_start_real_start_persists_last_task_and_temp_config(cloud_env, monkeypatch, tmp_path):
    """真实 TaskManager.start 路径：last_task.json 无密钥、临时配置带源语言与密钥。"""
    books = tmp_path / "books"
    books.mkdir(exist_ok=True)
    (books / "book.epub").write_bytes(b"x")
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last_task.json")
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **kw: FakeProc())
    # This test runner can leave asyncio.run_in_executor futures pending even
    # after the worker completes. Run the fake subprocess reader inline so the
    # test covers TaskManager persistence without depending on that executor.
    actual_get_running_loop = asyncio.get_running_loop

    class InlineLoop:
        def __getattr__(self, name):
            return getattr(actual_get_running_loop(), name)

        def run_in_executor(self, _executor, function):
            future = actual_get_running_loop().create_future()
            try:
                future.set_result(function())
            except Exception as exc:  # deliver errors like an executor future
                future.set_exception(exc)
            return future

    monkeypatch.setattr(server.asyncio, "get_running_loop", lambda: InlineLoop())

    async def scenario():
        await server.task_start(server.StartPayload(
            book="book.epub", model_source="cloud", api_key=CLOUD_KEY,
            source_language="ja", language="zh-hans"))
        # 临时配置只在子进程运行期存在（终态即清理），运行期读取
        cfg = json.loads((runs / "task_config.json").read_text(encoding="utf-8"))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        assert not (runs / "task_config.json").exists()  # 终态清理含密钥的临时配置
        return cfg

    cfg = asyncio.run(scenario())
    saved = json.loads((tmp_path / "last_task.json").read_text(encoding="utf-8"))
    assert saved["model_source"] == "cloud"
    assert saved["source_language"] == "ja"
    assert "api_key" not in saved
    assert cfg["source_language"] == "ja"
    assert cfg["api_key"] == CLOUD_KEY  # 密钥只进 0600 临时配置，不进命令行/last_task


def test_task_start_rejects_bad_source_language(cloud_env, fake_task):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.task_start(server.StartPayload(
            book="book.epub", model_source="cloud", api_key=CLOUD_KEY,
            source_language="klingon")))
    assert e.value.status_code == 400
    assert fake_task.starts == []


def test_task_start_auto_and_missing_default_to_auto(cloud_env, fake_task):
    asyncio.run(server.task_start(server.StartPayload(
        book="book.epub", model_source="cloud", api_key=CLOUD_KEY, source_language="")))
    assert fake_task.starts[-1]["payload"]["source_language"] == "auto"


def test_build_command_never_puts_key_on_command_line(cloud_env, monkeypatch, tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    cmd, cfg_path = server.TaskManager.build_command({
        "book": "book.epub", "api_key": CLOUD_KEY,
        "api_base": "https://api.example.com/v1", "model_name": "m",
        "source_language": "ja", "language": "zh-hans",
    }, resume=False)
    assert all(CLOUD_KEY not in part for part in cmd)
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    assert cfg["source_language"] == "ja" and cfg["api_key"] == CLOUD_KEY


def test_build_command_passes_sentence_mode_only_to_epub(cloud_env, monkeypatch, tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    _, epub_config = server.TaskManager.build_command({
        "book": "book.epub", "single_sentence": True,
    }, resume=False)
    epub_task_config = json.loads(Path(epub_config).read_text(encoding="utf-8"))
    _, txt_config = server.TaskManager.build_command({
        "book": "book.txt", "single_sentence": True,
    }, resume=False)

    assert epub_task_config["single_sentence"] is True
    assert "single_sentence" not in json.loads(Path(txt_config).read_text(encoding="utf-8"))


def test_single_sentence_default_is_saved_and_returned(cloud_env):
    result = asyncio.run(server.put_config({"single_sentence": True}))

    assert result["single_sentence"] is True
    assert json.loads(Path(cloud_env).read_text(encoding="utf-8"))["single_sentence"] is True


# ---------------------------------------------------------------------------
# ChatGPTAPI 提示模板：auto 绝不当作语言，明确源语言进入提示
# ---------------------------------------------------------------------------

def make_translator(**kw):
    from book_maker.translator import ChatGPTAPI
    return ChatGPTAPI("sk-test-0123456789abcdef", "simplified chinese",
                      api_base="http://127.0.0.1:9/v1", **kw)


def test_default_prompt_explicit_source_language():
    t = make_translator(source_language="japanese")
    msg = t.create_messages("hello")
    assert "from japanese to simplified chinese" in msg[-1]["content"]


def test_default_prompt_auto_has_no_source_clause():
    t = make_translator(source_language="auto")
    content = t.create_messages("hello")[-1]["content"]
    assert "from" not in content  # auto：不写源语言，模型自动判断
    t2 = make_translator()
    assert t2.create_messages("hello")[-1]["content"] == content


def test_auto_is_never_used_as_target_language():
    t = make_translator(source_language="auto")
    content = t.create_messages("hello")[-1]["content"]
    assert "auto" not in content.lower()
    assert "simplified chinese" in content  # 目标语言不受影响


def test_hymt_prompt_accepts_source_language():
    t = make_translator(translation_profile="hymt_fast", source_language="english")
    content = t.create_messages("hello")[-1]["content"]
    assert "from english into simplified chinese" in content


def test_hymt_prompt_auto_keeps_official_template():
    t = make_translator(translation_profile="hymt_fast", source_language="auto")
    content = t.create_messages("hello")[-1]["content"]
    assert "into simplified chinese" in content and "from" not in content


def test_custom_prompt_with_source_placeholder_is_replaced():
    t = make_translator(
        prompt_template="从{source_language}把`{text}`译成{language}",
        source_language="german")
    assert "从german把`hello`译成simplified chinese" in t.create_messages("hello")[-1]["content"]


def test_custom_prompt_without_source_placeholder_still_works():
    tpl = "Translate `{text}` to {language}"
    for src in ("auto", "french"):
        t = make_translator(prompt_template=tpl, source_language=src)
        content = t.create_messages("hi")[-1]["content"]
        # 回环 api_base + 简体目标按设计把字形约束前置（before_source=True），
        # 自定义模板正文原样保留在约束之后；模板无 {source_language} 占位符，
        # 源语言（auto/french）不会出现在提示里
        assert content.startswith("[Target Language Requirement]")
        assert content.endswith("Translate `hi` to simplified chinese")
        assert src not in content


def test_custom_prompt_auto_placeholder_not_language_name():
    t = make_translator(
        prompt_template="source={source_language}; text=`{text}`; target={language}",
        source_language="auto")
    content = t.create_messages("hello")[-1]["content"]
    assert "simplified chinese" in content
    assert content.split(";")[0].split("=")[1].strip() != "auto"


# ---------------------------------------------------------------------------
# 定时计划：无密钥持久化 + 到点按最新 profile 运行
# ---------------------------------------------------------------------------

def bind_schedule(mgr, task: dict, tmp_path: Path, monkeypatch) -> None:
    """隔离书库与 SCHEDULER 后绑定计划（put_schedule 会校验 book 在书库中）。"""
    books = tmp_path / "sched_books"
    books.mkdir(exist_ok=True)
    (books / "book.epub").write_bytes(b"x")
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "SCHEDULER", mgr)
    asyncio.run(server.put_schedule(server.SchedulePayload(task=task)))


def test_schedule_stores_source_fields_never_key(local_env, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)
    bind_schedule(mgr, {
        "book": "book.epub", "model_source": "local", "source_language": "ja",
        "language": "zh-hans", "api_key": "sk-should-not-persist-123456"},
        tmp_path, monkeypatch)
    st = mgr.status()
    assert st["task_model_source"] == "local"
    assert st["task_source_language"] == "ja"
    assert st["task_language"] == "zh-hans"
    assert "api_key" not in mgr.task
    on_disk = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert on_disk["task"]["model_source"] == "local"
    assert "sk-should-not-persist" not in json.dumps(on_disk)


def test_schedule_tick_resolves_local_port_live(local_env, monkeypatch, tmp_path):
    """计划存 model_source；到点用当时注入的活动端口（改端口即刻生效）。"""
    from test_webui_scheduler import FixedDatetime, day, make_env
    mgr = make_env(tmp_path, monkeypatch)
    bind_schedule(mgr, {"book": "book.epub", "model_source": "local",
                        "source_language": "auto", "language": "zh-hans"},
                  tmp_path, monkeypatch)
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", LOCAL_PORT_BASE)
    monkeypatch.setattr(server, "datetime", FixedDatetime)
    FixedDatetime.frozen = day(23, 5)
    asyncio.run(mgr.tick())
    payload = server.TASK.starts[-1]["payload"]
    assert payload["api_base"] == LOCAL_PORT_BASE
    assert payload["api_key"] == "local"

    # 本地模型换端口后，计划到点自动跟随（不依赖任何端口快照）
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:9400/v1")
    server.TASK.starts.clear()
    server.TASK.state = "idle"  # FakeTask 不会自己复位
    FixedDatetime.frozen = RealDatetime(2026, 3, 11, 23, 5)
    asyncio.run(mgr.tick())
    assert server.TASK.starts[-1]["payload"]["api_base"] == "http://127.0.0.1:9400/v1"


def test_schedule_tick_cloud_reads_latest_key(tmp_path, monkeypatch):
    """云端计划：档案无密钥，到点读当时 config.json 里的 Key。"""
    from test_webui_scheduler import FixedDatetime, day, make_env
    mgr = make_env(tmp_path, monkeypatch)
    bind_schedule(mgr, {"book": "book.epub", "model_source": "cloud",
                        "source_language": "en", "language": "zh-hans"},
                  tmp_path, monkeypatch)
    (tmp_path / "config.json").write_text(json.dumps({
        "api_key": CLOUD_KEY, "api_base": "https://api.example.com/v1",
        "model_name": "gpt-4o-mini"}), encoding="utf-8")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    monkeypatch.setattr(server, "datetime", FixedDatetime)
    FixedDatetime.frozen = day(23, 5)
    asyncio.run(mgr.tick())
    payload = server.TASK.starts[-1]["payload"]
    assert payload["api_key"] == CLOUD_KEY
    assert payload["api_base"] == "https://api.example.com/v1"
    assert payload["source_language"] == "en"


def test_schedule_legacy_task_without_model_source_defaults_cloud(tmp_path, monkeypatch):
    """旧计划档没有 model_source：按云端解析，行为与迁移前一致。"""
    from test_webui_scheduler import FixedDatetime, day, make_env
    mgr = make_env(tmp_path, monkeypatch)
    mgr.task = {"book": "book.epub", "language": "zh-hans"}  # 直接模拟旧档
    (tmp_path / "config.json").write_text(json.dumps({
        "api_key": CLOUD_KEY, "api_base": "https://api.example.com/v1"}), encoding="utf-8")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    monkeypatch.setattr(server, "datetime", FixedDatetime)
    FixedDatetime.frozen = day(23, 5)
    asyncio.run(mgr.tick())
    payload = server.TASK.starts[-1]["payload"]
    assert payload["model_source"] == "cloud"
    assert payload["api_key"] == CLOUD_KEY
    assert payload["api_base"] == "https://api.example.com/v1"


def test_schedule_tick_local_unavailable_logs_and_retries(tmp_path, monkeypatch):
    from test_webui_scheduler import FixedDatetime, day, make_env
    mgr = make_env(tmp_path, monkeypatch)
    bind_schedule(mgr, {"book": "book.epub", "model_source": "local"},
                  tmp_path, monkeypatch)
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "no-local-model.json")
    monkeypatch.setattr(server, "datetime", FixedDatetime)
    FixedDatetime.frozen = day(23, 5)
    asyncio.run(mgr.tick())
    assert server.TASK.starts == []
    assert any("本地模型不可用" in e for e in mgr.events)


# ---------------------------------------------------------------------------
# 试译接口：来源选择 + 掩码回落按 profile 取
# ---------------------------------------------------------------------------

class NullClient:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Msg:
    content = "STUB-TRANSLATE"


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
    """openai.OpenAI 替身：models.list / chat.completions 全部离线成功。"""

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
                id = "m1"

            return [_Row()]

    @property
    def models(self):
        return self._Models()


class CaptureTranslator:
    calls: list[dict] = []

    def __init__(self, key, language, api_base=None, translation_profile="standard",
                 source_language=None, **kw):
        self.openai_client = NullClient()
        CaptureTranslator.calls.append({
            "key": key, "api_base": api_base, "language": language,
            "profile": translation_profile, "source_language": source_language,
        })

    def set_gpt35_models(self, ollama_model=None, **kw):
        pass

    def translate(self, text, *a, **kw):
        return "STUB"

    def create_messages(self, text, *a, **kw):
        return [{"role": "user", "content": text}]


@pytest.fixture
def capture_translator(monkeypatch):
    monkeypatch.setattr("book_maker.translator.ChatGPTAPI", CaptureTranslator)
    monkeypatch.setattr("openai.OpenAI", StubOpenAI)  # models 列表 / chat 阶段全程离线
    actual_get_running_loop = asyncio.get_running_loop

    class InlineLoop:
        def __getattr__(self, name):
            return getattr(actual_get_running_loop(), name)

        def run_in_executor(self, _executor, function):
            future = actual_get_running_loop().create_future()
            try:
                future.set_result(function())
            except Exception as exc:
                future.set_exception(exc)
            return future

    monkeypatch.setattr(server.asyncio, "get_running_loop", lambda: InlineLoop())
    CaptureTranslator.calls.clear()
    return CaptureTranslator


def test_verify_local_uses_live_state_and_local_key(local_env, capture_translator):
    r = asyncio.run(server.verify_model(server.VerifyModelPayload(
        model_source="local", api_key="****cdef",  # 本地来源忽略掩码，不读云端 Key
        model_name="ignored", api_base="ignored",
        translation_profile="hymt_fast", source_language="en")))
    assert r["ok"] is True
    call = capture_translator.calls[-1]
    assert call["key"] == "local"
    assert call["api_base"] == LOCAL_PORT_BASE
    assert call["source_language"] == "english"
    assert r["model_source"] == "local"
    assert r["source_language"] == "english" and r["source_language_code"] == "en"


def test_verify_local_unavailable_raises(cloud_env, capture_translator):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.verify_model(server.VerifyModelPayload(model_source="local")))
    assert e.value.status_code == 400


def test_verify_cloud_masked_key_reads_cloud_profile(local_env, capture_translator):
    """掩码回落必须按 profile=cloud：本地可用但云端 profile 只回云端 Key。"""
    r = asyncio.run(server.verify_model(server.VerifyModelPayload(
        model_source="cloud", api_key="****cdef", source_language="auto")))
    assert r["ok"] is True
    assert capture_translator.calls[-1]["key"] == CLOUD_KEY
    assert r["model_source"] == "cloud"
    assert r["source_language"] == "自动识别"


def test_test_connection_local_source(local_env, capture_translator, monkeypatch):
    """test_connection 是列表类 GET（契约 §1.4）：本地来源用实时端口与占位 Key。"""
    created = []

    def fake_client(api_key, api_base):
        created.append({"api_key": api_key, "api_base": api_base})

        class _Models:
            @staticmethod
            def list():
                class _Row:
                    id = "local-model"

                return [_Row()]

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
    r = asyncio.run(server.test_connection(server.TestConnPayload(
        model_source="local", api_key="****cdef", source_language="ja")))
    assert r["ok"] is True
    assert capture_translator.calls == []              # 零 completion
    assert created[0]["api_key"] == "local"
    assert created[0]["api_base"] == LOCAL_PORT_BASE   # 实时端口


def test_test_connection_local_unavailable_raises(cloud_env, capture_translator):
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.test_connection(server.TestConnPayload(model_source="local")))
    assert e.value.status_code == 400


# ---------------------------------------------------------------------------
# 源语言口径助手
# ---------------------------------------------------------------------------

def test_normalize_source_language():
    assert server.normalize_source_language(None) == "auto"
    assert server.normalize_source_language("") == "auto"
    assert server.normalize_source_language("AUTO") == "auto"
    assert server.normalize_source_language("ja") == "ja"
    with pytest.raises(HTTPException):
        server.normalize_source_language("tlh")
