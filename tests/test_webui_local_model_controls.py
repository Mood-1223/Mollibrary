"""Offline API tests for local-model controls; no model downloads or processes."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi import BackgroundTasks, HTTPException

from webui import server


@pytest.fixture(autouse=True)
def local_model_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local_model.json")
    with server._LOCAL_MODEL_SETUP_LOCK:
        server._LOCAL_MODEL_SETUP_STATE.update(
            state="idle", mode="", error="", started_at=None, finished_at=None)
    yield tmp_path
    with server._LOCAL_MODEL_SETUP_LOCK:
        server._LOCAL_MODEL_SETUP_STATE.update(
            state="idle", mode="", error="", started_at=None, finished_at=None)


def test_devices_endpoint_returns_available_modes_without_health_polling(monkeypatch):
    from webui.local_llm import devices

    monkeypatch.setattr(devices, "detect_os", lambda: "linux")
    monkeypatch.setattr(devices, "build_kind_for", lambda mode, os_name: "vulkan")
    monkeypatch.setattr(devices, "enumerate_gpus", lambda os_name=None: [
        {"index": 0, "name": "Test GPU", "via": "stub"},
    ])
    result = server.local_model_devices()
    assert result == {
        "os": "linux", "gpu_supported": True,
        "devices": [{"index": 0, "name": "Test GPU", "via": "stub"}],
    }


@pytest.mark.parametrize("mode", ["auto", "cpu", "gpu:2"])
def test_setup_accepts_supported_mode_and_queues_background_task(mode):
    tasks = BackgroundTasks()
    result = asyncio.run(server.setup_local_model(server.LocalModelSetupPayload(mode=mode), tasks))
    expected_mode = "gpu:2" if mode == "gpu:2" else mode
    assert result["state"] == "running"
    assert result["mode"] == expected_mode
    assert len(tasks.tasks) == 1
    assert tasks.tasks[0].func is server._run_local_model_setup
    assert tasks.tasks[0].args == (expected_mode,)


@pytest.mark.parametrize("mode", ["skip", "gpu:-1", "hybrid"])
def test_setup_rejects_unsupported_mode_without_scheduling(mode):
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.setup_local_model(server.LocalModelSetupPayload(mode=mode), tasks))
    assert exc.value.status_code == 400
    assert tasks.tasks == []


@pytest.mark.parametrize("state", ["running", "stopping"])
def test_setup_rejects_concurrent_setup(state):
    with server._LOCAL_MODEL_SETUP_LOCK:
        server._LOCAL_MODEL_SETUP_STATE.update(state=state, mode="cpu")
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.setup_local_model(server.LocalModelSetupPayload(mode="auto"), tasks))
    assert exc.value.status_code == 409
    assert tasks.tasks == []


def test_local_translation_cannot_start_during_setup():
    with server._LOCAL_MODEL_SETUP_LOCK:
        server._LOCAL_MODEL_SETUP_STATE.update(state="running", mode="auto")
    task = server.TaskManager()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(task.start({"book": "not-created.epub", "model_source": "local"}))
    assert exc.value.status_code == 409


def test_background_setup_updates_active_runtime_without_touching_cloud_config(local_model_env, monkeypatch):
    import webui.local_llm as local_llm

    calls = []
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:8724/v1")
    monkeypatch.setattr(local_llm, "stage", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    monkeypatch.setattr(local_llm.runtime, "running_healthy", lambda root: "http://127.0.0.1:56779/v1")
    server._run_local_model_setup("cpu")
    status = server.local_model_setup_status()
    assert calls == [((local_model_env,), {
        "configure": True, "local_mode": "cpu", "interactive": False,
    })]
    assert status["state"] == "succeeded" and status["mode"] == "cpu"
    assert status["error"] == ""
    assert os.environ["BBM_ACTIVE_LOCAL_MODEL"] == "http://127.0.0.1:56779/v1"
    assert status["finished_at"] is not None
    assert not (local_model_env / "config.json").exists()


def test_background_setup_fails_and_clears_stale_runtime_if_service_is_unhealthy(local_model_env, monkeypatch):
    import webui.local_llm as local_llm

    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:8724/v1")
    monkeypatch.setattr(local_llm, "stage", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(local_llm.runtime, "running_healthy", lambda _root: None)
    server._run_local_model_setup("auto")
    status = server.local_model_setup_status()
    assert status["state"] == "failed"
    assert "没有检测到健康的托管服务" in status["error"]
    assert "BBM_ACTIVE_LOCAL_MODEL" not in os.environ


def test_background_setup_records_failure(local_model_env, monkeypatch):
    import webui.local_llm as local_llm

    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:8724/v1")
    def fail(*_args, **_kwargs):
        raise local_llm.StageError("mock setup failure")

    monkeypatch.setattr(local_llm, "stage", fail)
    server._run_local_model_setup("auto")
    status = server.local_model_setup_status()
    assert status["state"] == "failed"
    assert status["mode"] == "auto"
    assert "mock setup failure" in status["error"]
    assert "BBM_ACTIVE_LOCAL_MODEL" not in os.environ
    assert status["finished_at"] is not None


def test_stop_uses_managed_runtime_and_returns_status(local_model_env, monkeypatch):
    from webui.local_llm import runtime

    calls = []
    monkeypatch.setattr(runtime, "stop_managed", lambda root: calls.append(root) or "external")
    result = server.stop_local_model()
    assert calls == [local_model_env]
    assert result["status"] == "external"
    assert result["local"]["available"] is False


@pytest.mark.parametrize("status", ["stopped", "stale"])
def test_stop_clears_active_runtime_when_managed_service_is_gone(
        local_model_env, monkeypatch, status):
    from webui.local_llm import runtime

    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:8724/v1")
    monkeypatch.setattr(runtime, "stop_managed", lambda _root: status)
    result = server.stop_local_model()
    assert result["status"] == status
    assert "BBM_ACTIVE_LOCAL_MODEL" not in os.environ
    assert result["local"]["active"] is False


@pytest.mark.parametrize("status", ["external", "foreign", "unverified", "none"])
def test_stop_keeps_active_runtime_for_unmanaged_endpoints(
        local_model_env, monkeypatch, status):
    from webui.local_llm import runtime

    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", "http://127.0.0.1:8724/v1")
    monkeypatch.setattr(runtime, "stop_managed", lambda _root: status)
    result = server.stop_local_model()
    assert result["status"] == status
    assert os.environ["BBM_ACTIVE_LOCAL_MODEL"] == "http://127.0.0.1:8724/v1"
    assert result["local"]["active"] is True


def test_stop_is_rejected_while_setup_is_running(monkeypatch):
    from webui.local_llm import runtime

    monkeypatch.setattr(runtime, "stop_managed", lambda _root: pytest.fail("must not race setup"))
    with server._LOCAL_MODEL_SETUP_LOCK:
        server._LOCAL_MODEL_SETUP_STATE.update(state="running", mode="auto")
    with pytest.raises(HTTPException) as exc:
        server.stop_local_model()
    assert exc.value.status_code == 409


def test_setup_is_rejected_while_local_translation_is_running(monkeypatch):
    monkeypatch.setattr(server.TASK, "state", "running")
    monkeypatch.setattr(server.TASK, "active_model_source", "local")
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.setup_local_model(server.LocalModelSetupPayload(mode="cpu"), tasks))
    assert exc.value.status_code == 409
    assert tasks.tasks == []


def test_stop_is_rejected_while_local_translation_is_running(monkeypatch):
    from webui.local_llm import runtime

    monkeypatch.setattr(server.TASK, "state", "running")
    monkeypatch.setattr(server.TASK, "active_model_source", "local")
    monkeypatch.setattr(runtime, "stop_managed", lambda _root: pytest.fail("must not stop active local task"))
    with pytest.raises(HTTPException) as exc:
        server.stop_local_model()
    assert exc.value.status_code == 409


def test_setup_cannot_start_during_stop(monkeypatch):
    from webui.local_llm import runtime

    def stop_then_try_setup(_root):
        tasks = BackgroundTasks()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(server.setup_local_model(server.LocalModelSetupPayload(mode="cpu"), tasks))
        assert exc.value.status_code == 409
        assert tasks.tasks == []
        return "external"

    monkeypatch.setattr(runtime, "stop_managed", stop_then_try_setup)
    assert server.stop_local_model()["status"] == "external"


def test_catalog_endpoint_lists_models_and_cache_status(local_model_env):
    from webui.local_llm import manifest, store

    models_dir = store.cache_dir(local_model_env) / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    # 模拟仅缓存了一个尺寸匹配的文件
    gemma = manifest.MODEL_CATALOG["translategemma-4b"]
    p = models_dir / gemma["file"]
    with p.open("wb") as f:
        f.truncate(gemma["bytes"])

    result = server.local_model_catalog()
    assert result["default"] == manifest.DEFAULT_MODEL_KEY
    by_key = {m["key"]: m for m in result["models"]}
    assert set(by_key) == {
        "hymt2-1.8b", "translategemma-4b", "hunyuan-mt-7b",
        "index-translate-2b", "index-translate-9b",
    }
    assert by_key["translategemma-4b"]["cached"] is True
    assert by_key["hymt2-1.8b"]["cached"] is False
    assert by_key["hunyuan-mt-7b"]["cached"] is False


def test_setup_accepts_and_forwards_model_key(local_model_env, monkeypatch):
    import webui.local_llm as local_llm

    tasks = BackgroundTasks()
    res = asyncio.run(server.setup_local_model(
        server.LocalModelSetupPayload(mode="auto", model_key="translategemma-4b"), tasks))
    assert res["state"] == "running"
    assert res["model_key"] == "translategemma-4b"
    assert tasks.tasks[0].args == ("auto", "translategemma-4b")

    calls = []
    monkeypatch.setattr(local_llm, "stage", lambda *a, **kw: calls.append((a, kw)) or True)
    monkeypatch.setattr(local_llm.runtime, "running_healthy", lambda _root: "http://127.0.0.1:8724/v1")
    server._run_local_model_setup("auto", "translategemma-4b")
    assert calls == [((local_model_env,), {
        "configure": True, "local_mode": "auto", "interactive": False,
        "model_key": "translategemma-4b",
    })]


def test_setup_rejects_unknown_model_key():
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.setup_local_model(
            server.LocalModelSetupPayload(mode="auto", model_key="nonexistent-model"), tasks))
    assert exc.value.status_code == 400
    assert tasks.tasks == []


def test_local_model_state_exposes_model_label(local_model_env):
    import json
    from webui.local_llm import manifest

    (local_model_env / "local_model.json").write_text(json.dumps({
        "api_base": "http://127.0.0.1:8724/v1",
        "model": "hymt2-local",
        "model_key": "translategemma-4b",
        "device_label": "Test GPU",
    }), encoding="utf-8")
    st = server.local_model_state(probe=False)
    assert st["model_name"] == "hymt2-local"
    assert st["model_key"] == "translategemma-4b"
    assert st["model_label"] == manifest.MODEL_CATALOG["translategemma-4b"]["label"]


def test_outputs_open_validates_and_invokes_open_file(local_model_env, monkeypatch):
    from starlette.requests import Request

    books = local_model_env / "books"
    books.mkdir(exist_ok=True)
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    epub_out = books / "sample_bilingual.epub"
    epub_out.write_bytes(b"PK\x03\x04")
    monkeypatch.setattr(server, "local_open_state", lambda: {"enabled": True, "reason": ""})

    opened = []
    monkeypatch.setattr(server, "_open_file", lambda p: opened.append(p))

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/outputs/open",
        "headers": [(b"host", b"127.0.0.1:8723")],
        "client": ("127.0.0.1", 55000),
        "server": ("127.0.0.1", 8723),
        "scheme": "http",
    }
    req = Request(scope)
    res = asyncio.run(server.outputs_open(server.RevealPayload(kind="translation", name="sample_bilingual.epub"), req))
    assert res["ok"] is True
    assert opened == [epub_out.resolve()]

    # Remote request must be refused
    remote_req = Request({**scope, "client": ("10.0.0.2", 55000)})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.outputs_open(server.RevealPayload(kind="translation", name="sample_bilingual.epub"), remote_req))
    assert exc.value.status_code == 403


def test_devices_endpoint_prefers_cached_runtime_vulkan_indices(local_model_env, monkeypatch):
    from webui.local_llm import devices, fetch

    fake_server = local_model_env / "llama-server.exe"
    fake_server.write_text("", encoding="utf-8")
    monkeypatch.setattr(devices, "detect_os", lambda: "windows")
    monkeypatch.setattr(devices, "build_kind_for", lambda mode, os_name: "vulkan")
    monkeypatch.setattr(fetch, "find_cached_server", lambda root, os_name=None, kind="vulkan": fake_server)
    monkeypatch.setattr(devices, "enumerate_runtime_gpus", lambda srv: [
        {"index": 0, "name": "AMD Radeon RX 9070 GRE", "via": "Vulkan"},
    ])
    monkeypatch.setattr(devices, "enumerate_gpus", lambda os_name=None: pytest.fail("should not fall back to WMI"))
    result = server.local_model_devices()
    assert result["devices"] == [{"index": 0, "name": "AMD Radeon RX 9070 GRE", "via": "Vulkan"}]


def test_index_translate_catalog_passes_jinja_and_no_thinking_args():
    from webui.local_llm import manifest, runtime

    try:
        manifest.select_model("index-translate-2b")
        args = runtime.build_args("srv", "m.gguf", "127.0.0.1", 8724, 4096, 1, 4, "vulkan", 24,
                                  extra_args=manifest.MODEL_EXTRA_ARGS)
        assert "--jinja" in args
        assert "--chat-template-kwargs" in args
        assert '{"enable_thinking":false}' in args
    finally:
        manifest.select_model(manifest.DEFAULT_MODEL_KEY)


def test_background_setup_records_live_progress_and_clears_on_done(local_model_env, monkeypatch):
    import webui.local_llm as local_llm

    seen_progress = []

    def fake_stage(*_args, **_kwargs):
        local_llm.fetch.emit_progress("download", "model.gguf", done=500, total=1000, speed_bps=250)
        seen_progress.append(server.local_model_setup_status()["progress"])
        return True

    monkeypatch.setattr(local_llm, "stage", fake_stage)
    monkeypatch.setattr(local_llm.runtime, "running_healthy", lambda _root: "http://127.0.0.1:8724/v1")
    server._run_local_model_setup("auto", "index-translate-2b")
    assert seen_progress == [{
        "stage": "download", "label": "model.gguf",
        "done": 500, "total": 1000, "pct": 50.0, "speed_bps": 250,
    }]
    status = server.local_model_setup_status()
    assert status["state"] == "succeeded"
    assert status["progress"] is None
