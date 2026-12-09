"""设置页诊断 additive 字段的离线测试：EPUBCheck 探测与数据目录 locations。

纪律（与 test_webui_api_style.py 相同）：
* 不起整个 webui app —— 直接调用探测/工具函数与 /api/info 路由函数；
* 不发真实网络请求，不依赖本机是否装了 Java / EPUBCheck；
* 书库 / runs / 文档目录全部落在 tmp_path，绝不碰真实用户数据。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from book_maker import epubcheck as epubcheck_mod
from webui import server


def _probe_fresh() -> dict:
    """绕过 lru_cache 直接调用探测函数，保证 monkeypatch 生效。"""
    return server._epubcheck_probe.__wrapped__()


def _stub_exe(path: Path, body: str) -> str:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.fixture(autouse=True)
def isolated_epubcheck_env(monkeypatch):
    monkeypatch.delenv("BBM_EPUBCHECK_JAR", raising=False)


# ---------------------------------------------------------------------------
# EPUBCheck 探测：Java 与 EPUBCheck 本体缺一不可
# ---------------------------------------------------------------------------

def test_epubcheck_missing_java_reports_java_missing(monkeypatch):
    monkeypatch.setattr(epubcheck_mod.shutil, "which", lambda name: None)
    probe = _probe_fresh()
    assert probe["available"] is False
    assert probe["java"] is False
    assert probe["found"] is False
    assert probe["reason"] == "java_missing"


def test_epubcheck_java_alone_is_not_reported_available(monkeypatch):
    """只有 Java、没有 EPUBCheck 可执行/JAR 时绝不误报可用。"""
    monkeypatch.setattr(
        epubcheck_mod.shutil, "which",
        lambda name: "/stub/java" if name == "java" else None)
    probe = _probe_fresh()
    assert probe["available"] is False
    assert probe["java"] is True
    assert probe["found"] is False
    assert probe["reason"] == "epubcheck_missing"


def test_epubcheck_exe_on_path_reports_version(tmp_path, monkeypatch):
    exe = _stub_exe(tmp_path / "epubcheck", '#!/bin/sh\necho "epubcheck version 5.2.1"\n')
    java = _stub_exe(tmp_path / "java", '#!/bin/sh\nexit 0\n')

    def fake_which(name):
        return {"java": java, "epubcheck": exe}.get(name)

    monkeypatch.setattr(epubcheck_mod.shutil, "which", fake_which)
    probe = _probe_fresh()
    assert probe["available"] is True
    assert probe["version"] == "5.2.1"
    assert probe["source"] == "exe"
    assert probe["reason"] == ""


def test_epubcheck_jar_via_env_reports_version(tmp_path, monkeypatch):
    java = _stub_exe(tmp_path / "java", '#!/bin/sh\necho "EPUBCheck v4.2.6"\n')
    jar = tmp_path / "epubcheck.jar"
    jar.write_bytes(b"PK fake jar")
    monkeypatch.setattr(
        epubcheck_mod.shutil, "which",
        lambda name: java if name == "java" else None)
    monkeypatch.setenv("BBM_EPUBCHECK_JAR", str(jar))
    probe = _probe_fresh()
    assert probe["available"] is True
    assert probe["version"] == "4.2.6"
    assert probe["source"] == "jar"


def test_epubcheck_jar_env_missing_file_is_not_available(tmp_path, monkeypatch):
    java = _stub_exe(tmp_path / "java", '#!/bin/sh\nexit 0\n')
    monkeypatch.setattr(
        epubcheck_mod.shutil, "which",
        lambda name: java if name == "java" else None)
    monkeypatch.setenv("BBM_EPUBCHECK_JAR", str(tmp_path / "nope.jar"))
    probe = _probe_fresh()
    assert probe["available"] is False
    assert probe["reason"] == "epubcheck_missing"


def test_epubcheck_broken_exe_reports_broken(tmp_path, monkeypatch):
    exe = _stub_exe(tmp_path / "epubcheck", '#!/bin/sh\nexit 3\n')
    java = _stub_exe(tmp_path / "java", '#!/bin/sh\nexit 0\n')

    def fake_which(name):
        return {"java": java, "epubcheck": exe}.get(name)

    monkeypatch.setattr(epubcheck_mod.shutil, "which", fake_which)
    real_run = epubcheck_mod.subprocess.run
    timeouts: list[float] = []

    def spy_run(argv, **kwargs):
        timeouts.append(kwargs["timeout"])
        return real_run(argv, **kwargs)

    monkeypatch.setattr(epubcheck_mod.subprocess, "run", spy_run)
    probe = _probe_fresh()
    assert probe["available"] is False
    assert probe["found"] is True
    assert probe["reason"] == "epubcheck_broken"
    # /api/info 同步运行探测：单候选超时必须短（<=5s），两个候选串行也不得长时间阻塞
    assert timeouts and max(timeouts) <= 5

    def raise_timeout(argv, **kwargs):
        raise epubcheck_mod.subprocess.TimeoutExpired(cmd=argv, timeout=kwargs["timeout"])

    monkeypatch.setattr(epubcheck_mod.subprocess, "run", raise_timeout)
    probe = _probe_fresh()
    assert probe["available"] is False
    assert probe["found"] is True
    assert probe["reason"] == "epubcheck_broken"


# ---------------------------------------------------------------------------
# 数据目录 locations：路径实时取自当前配置来源
# ---------------------------------------------------------------------------

def test_settings_locations_resolve_from_current_sources(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    runs = tmp_path / "runs"
    runs.mkdir()
    docs = tmp_path / "docs"  # 故意不创建：exists 必须如实为 False
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setenv("MOL_DOC_DIR", str(docs))
    monkeypatch.delenv("BBM_LLM_CACHE", raising=False)

    from webui.local_llm import store as llm_store

    locations = server._settings_locations()
    assert locations["books"] == {"path": str(books.resolve()), "exists": True}
    assert locations["runs"] == {"path": str(runs.resolve()), "exists": True}
    assert locations["documents"]["path"] == str(docs.expanduser().resolve())
    assert locations["documents"]["exists"] is False
    assert locations["llm_cache"]["path"] == str(
        llm_store.cache_dir(server.PROJECT_ROOT).expanduser().resolve())
    assert locations["llm_config"]["path"] == str(
        Path(server.LOCAL_MODEL_PATH).expanduser().resolve())


def test_settings_locations_llm_cache_respects_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BBM_LLM_CACHE", str(tmp_path / "custom-cache"))
    locations = server._settings_locations()
    assert locations["llm_cache"]["path"] == str((tmp_path / "custom-cache").expanduser().resolve())
    assert locations["llm_cache"]["exists"] is False


def test_settings_locations_reads_contract_paths(tmp_path, monkeypatch):
    """活跃模型契约中的模型文件与 llama-server 路径必须透出；缺失时为未配置。"""
    contract_path = tmp_path / "local_model.json"
    model_file = tmp_path / "models" / "hymt2.gguf"
    model_file.parent.mkdir()
    model_file.write_bytes(b"x")
    server_bin = tmp_path / "llama-server"  # 不存在
    contract_path.write_text(json.dumps({
        "schema": "mollibrary-local-model-v1",
        "runtime": {"model_path": str(model_file), "server_path": str(server_bin)},
    }), encoding="utf-8")
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", contract_path)

    locations = server._settings_locations()
    assert locations["llm_model_file"] == {"path": str(model_file.resolve()), "exists": True}
    assert locations["llm_server_bin"] == {"path": str(server_bin.resolve()), "exists": False}


def test_settings_locations_without_contract_marks_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "missing.json")
    locations = server._settings_locations()
    assert locations["llm_model_file"] == {"path": "", "exists": False}
    assert locations["llm_server_bin"] == {"path": "", "exists": False}


@pytest.mark.parametrize("bad_runtime", [
    ["gguf", "llama-server"],
    "should-be-dict",
    42,
])
def test_settings_locations_malformed_runtime_treated_as_unconfigured(
        tmp_path, monkeypatch, bad_runtime):
    """runtime 为语法合法 JSON 但类型错误（list/str/int）时不得抛 AttributeError
    拖垮 /api/info，应按未配置处理。回归：`or {}` 只兜住空值，非空非 dict 会透传。"""
    contract_path = tmp_path / "local_model.json"
    contract_path.write_text(json.dumps({"runtime": bad_runtime}), encoding="utf-8")
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", contract_path)
    locations = server._settings_locations()
    assert locations["llm_model_file"] == {"path": "", "exists": False}
    assert locations["llm_server_bin"] == {"path": "", "exists": False}


# ---------------------------------------------------------------------------
# /api/info：additive 字段不破坏既有契约
# ---------------------------------------------------------------------------

def test_info_adds_epubcheck_and_locations_without_breaking_old_fields(
        tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_calibre_probe",
                        lambda: {"available": False, "version": None})
    monkeypatch.setattr(
        server, "_epubcheck_probe",
        lambda: {"available": False, "java": False, "found": False,
                 "version": None, "reason": "java_missing", "source": None})
    books = tmp_path / "books"
    books.mkdir()
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", runs)

    out = asyncio.run(server.info())
    # 既有字段原样保留
    assert out["books_dir"] == str(books)
    assert out["runs_dir"] == str(runs)
    assert out["calibre"] == {"available": False, "version": None}
    # 新增字段
    assert out["epubcheck"]["reason"] == "java_missing"
    assert out["locations"]["books"]["path"] == str(books.resolve())
    assert out["locations"]["runs"]["exists"] is True
