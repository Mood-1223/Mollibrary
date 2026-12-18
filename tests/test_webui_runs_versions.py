"""任务运行持久化（runs.json / task.log）、restart 语义、导出与版本快照的离线测试。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不起整个 webui app —— 直接调用路由函数 / TaskManager；
* 不发任何真实网络请求：子进程用 FakeProc 替身，ebook-convert 用 stub；
* config.json / 书库 / runs / 版本目录全部落在 tmp_path，绝不碰真实用户数据。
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
PROXY_ENV_VARS = ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
                  "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")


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
    (books / "book.epub").write_bytes(b"original")
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last_task.json")
    for name in PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    isolated_log = logging.Logger("webui.runs", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return tmp_path


class FakeProc:
    """TaskManager.start 的最小子进程替身：按脚本输出日志行后退出。"""

    def __init__(self, lines=(), returncode=0):
        self._lines = list(lines)
        self._code = returncode
        self.pid = 4321
        self.stdout = self

    def readline(self):
        return self._lines.pop(0) if self._lines else ""

    def wait(self):
        return self._code


def start_and_wait(monkeypatch, tmp_path, lines=(), returncode=0, **payload_kw):
    """真 TaskManager 跑一轮（子进程替身），返回 (TASK, 捕获的 cmd)。"""
    captured = {}

    def fake_popen(cmd, **kw):
        captured["cmd"] = cmd
        return FakeProc(lines, returncode)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    payload = {"book": "book.epub", "model_source": "cloud",
               "api_key": KEY, "api_base": "http://127.0.0.1:9/v1", **payload_kw}

    async def scenario():
        await server.task_start(server.StartPayload(**payload))
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)

    asyncio.run(scenario())
    return server.TASK, captured["cmd"]


# ---------------------------------------------------------------------------
# 运行记录：成功路径 / 密钥零落盘 / status 增量字段
# ---------------------------------------------------------------------------

def test_run_record_persisted_on_success(tmp_path, monkeypatch):
    (server.BOOKS_DIR / "book_bilingual.epub").write_bytes(b"done")  # 预置正本供 outputs 统计
    task, _ = start_and_wait(monkeypatch, tmp_path)
    rows = server.load_runs_index()
    assert len(rows) == 1
    row = rows[0]
    assert row["run_id"] == task.run_id and task.run_id.startswith("r")
    assert row["status"] == "completed" and row["exit_code"] == 0
    assert row["book"] == str(server.BOOKS_DIR / "book.epub")
    assert row["book_name"] == "book.epub"
    assert row["model_source"] == "cloud"
    assert row["api_style"] == "openai"
    assert row["started_by_scheduler"] is False
    assert row["finished_at"] and row["duration_ms"] >= 0
    assert {"file": "book_bilingual.epub", "format": "epub", "size": 4} in row["outputs"]
    # 参数快照：无 api_key、api_base 已 scrub
    assert "api_key" not in row["start_payload"]
    blob = json.dumps(rows, ensure_ascii=False)
    assert KEY not in blob
    # 日志文件落盘（与内存队列同文本、已脱敏）
    log = Path(row["log_path"])
    assert log.is_file()
    text = log.read_text(encoding="utf-8")
    assert "启动任务" in text and KEY not in text  # [webui] 前缀按 rich 标签剥离
    assert task.logs[0] in text.splitlines()


def test_status_fields_exposed(tmp_path, monkeypatch):
    task, _ = start_and_wait(monkeypatch, tmp_path)
    st = task.status()
    assert st["run_id"] == task.run_id
    assert st["log_path"] == str(server.RUNS_DIR / task.run_id / "task.log")
    assert st["error_summary"] is None       # 成功无归因
    assert st["cause"] is None


def test_run_record_survives_across_endpoints(tmp_path, monkeypatch):
    task, _ = start_and_wait(monkeypatch, tmp_path)
    listed = asyncio.run(server.task_runs(limit=10))
    assert listed["runs"][0]["run_id"] == task.run_id
    detail = asyncio.run(server.task_run_detail(task.run_id))
    assert detail["status"] == "completed"
    assert any("启动任务" in line for line in detail["log_tail"])
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.task_run_detail("r20300101-000000-ghost"))
    assert e.value.status_code == 404


def test_task_runs_limit_and_order(tmp_path, monkeypatch):
    for _ in range(3):
        start_and_wait(monkeypatch, tmp_path)
    listed = asyncio.run(server.task_runs())["runs"]
    assert len(listed) == 3
    started = [r["started_at"] for r in listed]
    assert started == sorted(started, reverse=True)   # 新→旧
    limited = asyncio.run(server.task_runs(limit=1))["runs"]
    assert len(limited) == 1 and limited[0]["run_id"] == listed[0]["run_id"]


def test_run_log_endpoint_text_and_download(tmp_path, monkeypatch):
    task, _ = start_and_wait(monkeypatch, tmp_path)
    resp = asyncio.run(server.task_run_log(task.run_id))
    assert "启动任务" in resp.body.decode("utf-8")
    assert resp.media_type.startswith("text/plain")
    dl = asyncio.run(server.task_run_log(task.run_id, download=1))
    assert dl.filename == f"{task.run_id}-task.log"
    with pytest.raises(HTTPException) as e:
        asyncio.run(server.task_run_log("evil/../run"))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        asyncio.run(server.task_run_log("r20300101-000000-ghost"))


def test_temp_config_with_key_deleted_at_terminal(tmp_path, monkeypatch):
    """含明文 api_key 的临时 task_config.json：运行期存在（0600），终态即清理。"""
    import stat as stat_mod

    captured = {}

    def fake_popen(cmd, **kw):
        captured["cmd"] = cmd
        return FakeProc([], 0)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        await server.task_start(server.StartPayload(
            book="book.epub", model_source="cloud", api_key=KEY,
            api_base="http://127.0.0.1:9/v1"))
        cfg_file = server.RUNS_DIR / "task_config.json"
        assert cfg_file.exists()
        assert stat_mod.S_IMODE(cfg_file.stat().st_mode) == 0o600
        assert KEY in cfg_file.read_text(encoding="utf-8")
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)
        assert not cfg_file.exists()          # 终态清理（成功路径）

    asyncio.run(scenario())


def test_temp_config_deleted_on_popen_failure(tmp_path, monkeypatch):
    def raise_popen(cmd, **kw):
        raise OSError("python not found")

    monkeypatch.setattr(server.subprocess, "Popen", raise_popen)
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        with pytest.raises(OSError):
            await server.task_start(server.StartPayload(
                book="book.epub", model_source="cloud", api_key=KEY,
                api_base="http://127.0.0.1:9/v1"))

    asyncio.run(scenario())
    assert not (server.RUNS_DIR / "task_config.json").exists()   # Popen 失败路径也清理


def test_proxy_credentials_never_persist(tmp_path, monkeypatch):
    """m1：proxy（及 api_base）里的 userinfo 在 runs.json / last_task.json 落盘前清掉。"""
    proxy = "socks5://alice:hunter2@127.0.0.1:1080"
    task, _ = start_and_wait(monkeypatch, tmp_path, proxy=proxy)
    runs_blob = json.dumps(server.load_runs_index(), ensure_ascii=False)
    assert "alice" not in runs_blob and "hunter2" not in runs_blob
    row = server.find_run_entry(task.run_id)
    assert row["start_payload"]["proxy"] == "socks5://***@127.0.0.1:1080"
    last = Path(server.LAST_TASK_PATH).read_text(encoding="utf-8")
    assert "alice" not in last and "hunter2" not in last


def test_schedule_payload_scrubs_proxy(tmp_path, monkeypatch):
    """m1：schedule.json 归档的任务参数同样不带代理凭据。"""
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)
    asyncio.run(server.put_schedule(server.SchedulePayload(task={
        "book": "book.epub", "model_source": "cloud",
        "proxy": "socks5://alice:hunter2@127.0.0.1:1080",
        "api_base": "http://alice:secret-pw@example.com/v1",
    })))
    on_disk = Path(server.SCHEDULE_PATH).read_text(encoding="utf-8")
    assert "hunter2" not in on_disk and "alice" not in on_disk
    assert "secret-pw" not in on_disk


def test_version_key_collision_proof():
    """m3：清洗后同名的不同书绝不共享版本池（稳定短哈希区分）。"""
    assert server.version_key_for("book") == server.version_key_for("book")     # 稳定
    assert server.version_key_for("a:b") != server.version_key_for("a/b")       # 清洗同名
    k = server.version_key_for("book")
    assert k.startswith("book-") and len(k.split("-", 1)[1]) == 8


def test_scheduler_runs_marked(tmp_path, monkeypatch):
    captured = {}

    def fake_popen(cmd, **kw):
        captured["cmd"] = cmd
        return FakeProc([], 0)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    async def scenario():
        await server.TASK.start({"book": str(server.BOOKS_DIR / "book.epub"),
                                 "api_key": KEY, "api_base": "http://127.0.0.1:9/v1",
                                 "model_source": "cloud"},
                                resume=False, on_complete=lambda: None)
        await asyncio.wait_for(server.TASK._reader_task, timeout=5)

    asyncio.run(scenario())
    row = server.load_runs_index()[0]
    assert row["started_by_scheduler"] is True
    assert row["status"] == "completed"


# ---------------------------------------------------------------------------
# 失败：归因分类 + 中文单行 error_summary + stopped 状态
# ---------------------------------------------------------------------------

def test_failure_record_classified_as_auth(tmp_path, monkeypatch):
    lines = ["Traceback (most recent call last):",
             "Error code: 401 - {'error': {'message': 'Incorrect API key'}}"]
    task, _ = start_and_wait(monkeypatch, tmp_path, lines=lines, returncode=1)
    st = task.status()
    assert st["state"] == "failed"
    assert st["cause"] == "auth"
    assert st["error_summary"] and "\n" not in st["error_summary"]
    assert "401" in st["error_summary"] or "认证" in st["error_summary"]
    row = server.load_runs_index()[0]
    assert row["status"] == "failed" and row["cause"] == "auth"
    assert row["error_summary"] == st["error_summary"]
    assert row["log_path"] and Path(row["log_path"]).is_file()
    assert "401" in "\n".join(server._read_log_tail(task.run_id, 100))


def test_failure_api_key_never_in_log_or_record(tmp_path, monkeypatch):
    lines = ["Error code: 429 - quota exceeded for key " + KEY]
    task, _ = start_and_wait(monkeypatch, tmp_path, lines=lines, returncode=1)
    blob = json.dumps(server.load_runs_index(), ensure_ascii=False)
    log_text = (server.RUNS_DIR / task.run_id / "task.log").read_text(encoding="utf-8")
    assert KEY not in blob                       # runs.json 绝不带密钥
    assert KEY not in log_text and "****" in log_text  # task.log 已脱敏


def test_classify_failure_rules():
    cases = [
        (["Error code: 401 - Invalid API key provided"], "auth"),
        (["Permission denied: you cannot access this resource"], "auth"),
        (["Error code: 429 - Rate limit reached"], "quota"),
        (["您的余额不足，请充值"], "quota"),
        (["OSError: executable file not found: ebook-convert"], "calibre_missing"),
        (["ModuleNotFoundError: No module named 'tiktoken'"], "dependency"),
        (["ConnectionError: Connection to api.example.com timed out"], "network"),
        (["https://user:pass@proxy:1080 connect failed"], "network"),
    ]
    for lines, cause in cases:
        got, summary = server.classify_failure(lines, 1)
        assert got == cause, (lines, got)
        assert summary and "\n" not in summary
    # crash：取最后异常行做摘要
    cause, summary = server.classify_failure(["step1 ok", "ValueError: bad thing happened"], 2)
    assert cause == "crash" and summary == "ValueError: bad thing happened"
    # 空日志 → 兜底摘要
    cause, summary = server.classify_failure([], 3)
    assert cause == "crash" and "code=3" in summary


def test_stopped_run_record(tmp_path, monkeypatch):
    task, _ = start_and_wait(monkeypatch, tmp_path, returncode=0)
    # 直接以 stop_requested 视角复核持久化口径：stop 路径写 "stopped"
    tm = server.TaskManager()
    tm.state = "running"
    tm.stop_requested = True
    tm.run_id = task.run_id
    tm.started_at = task.started_at
    tm.finished_at = task.finished_at or task.started_at
    tm.book = task.book
    tm._run_entry_base = dict(server.find_run_entry(task.run_id))
    tm._run_entry_base["run_id"] = task.run_id
    tm._finish_run_record("stopped", 0)
    row = server.find_run_entry(task.run_id)
    assert row["status"] == "stopped"


# ---------------------------------------------------------------------------
# restart 语义：快照正本 → 清 .bin/temp → 不带 --resume
# ---------------------------------------------------------------------------

def test_restart_snapshots_and_clears(tmp_path, monkeypatch):
    book = server.BOOKS_DIR / "book.epub"
    (server.BOOKS_DIR / "book_bilingual.epub").write_bytes(b"old-output")
    server.bin_path_for(book).write_bytes(b"checkpoint")
    (server.BOOKS_DIR / "book_bilingual_temp.epub").write_bytes(b"partial")

    task, cmd = start_and_wait(monkeypatch, tmp_path, restart=True)
    assert "--resume" not in cmd
    assert task.resume_used is False
    assert not server.bin_path_for(book).exists()
    assert not (server.BOOKS_DIR / "book_bilingual_temp.epub").exists()
    assert (server.BOOKS_DIR / "book_bilingual.epub").read_bytes() == b"old-output"  # 正本未被删

    # 手动版本快照（run_id=None, status=manual）
    versions = server.load_versions_index()
    manual = [v for v in versions if v["run_id"] is None and v["status"] == "manual"]
    assert len(manual) == 1
    assert manual[0]["book"] == "book.epub"
    vfile = (server.RUNS_DIR / "versions" / manual[0]["book_key"] / manual[0]["file_name"])
    assert vfile.read_bytes() == b"old-output"

    # 成功完成后：新正本（本次 FakeProc 不会写盘，故快照跳过）与运行记录均存在
    row = server.find_run_entry(task.run_id)
    assert row["start_payload"]["restart"] is True
    assert "api_key" not in row["start_payload"]


def test_restart_without_existing_output_still_runs(tmp_path, monkeypatch):
    task, cmd = start_and_wait(monkeypatch, tmp_path, restart=True)
    assert "--resume" not in cmd
    assert server.load_versions_index() == []          # 无正本 → 无快照
    assert server.find_run_entry(task.run_id)["status"] == "completed"


# ---------------------------------------------------------------------------
# 版本快照：成功运行 / 索引 / 下载 / 每书 20 份上限
# ---------------------------------------------------------------------------

def test_version_snapshot_on_success_and_download(tmp_path, monkeypatch):
    (server.BOOKS_DIR / "book_bilingual.epub").write_bytes(b"final-output")
    task, _ = start_and_wait(monkeypatch, tmp_path)
    versions = asyncio.run(server.versions(book="book.epub"))["versions"]
    assert len(versions) == 2  # pre-existing output protected before replacing it
    assert versions[1]["status"] == "manual"
    assert server._version_path(versions[1]).read_bytes() == b"final-output"
    row = versions[0]
    assert row["run_id"] == task.run_id and row["status"] == "completed"
    assert row["format"] == "epub" and row["size"] == len(b"final-output")
    assert row["created_at"]
    dl = asyncio.run(server.version_download(row["version_id"]))
    assert dl.path.read_bytes() == b"final-output"
    assert (server.BOOKS_DIR / "book_bilingual.epub").read_bytes() == b"final-output"  # 正本原样

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.version_download("../../etc/passwd"))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        asyncio.run(server.version_download("ghost__never.epub"))


def test_versions_capped_at_20_per_book(tmp_path, monkeypatch):
    book = server.BOOKS_DIR / "book.epub"
    (server.BOOKS_DIR / "book_bilingual.epub").write_bytes(b"x")
    for i in range(23):
        server.snapshot_version(book, f"r20260101-0000{i:02d}-b", status="completed")
    versions = server.load_versions_index()
    per_book = [v for v in versions if v["book_key"] == server.version_key_for("book")]
    assert len(per_book) == server.VERSIONS_PER_BOOK
    kept_ids = {v["version_id"] for v in per_book}
    assert "r20260101-000022-b__book_bilingual.epub" in kept_ids   # 最新保留
    assert "r20260101-000000-b__book_bilingual.epub" not in kept_ids  # 最旧淘汰
    vdir = server.RUNS_DIR / "versions" / server.version_key_for("book")
    assert len(list(vdir.iterdir())) == server.VERSIONS_PER_BOOK
    assert (server.BOOKS_DIR / "book_bilingual.epub").read_bytes() == b"x"  # 正本永不删


# ---------------------------------------------------------------------------
# 导出：ebook-convert 全程 mock；正本永不改动
# ---------------------------------------------------------------------------

@pytest.fixture
def canonical_book(tmp_path):
    src = server.BOOKS_DIR / "book_bilingual.epub"
    src.write_bytes(b"canonical-bytes")
    return src


def body(resp):
    """outputs_export 返回 JSONResponse（带状态码的契约形状）；解出 JSON 体。"""
    assert resp.media_type == "application/json"
    return json.loads(resp.body)


def stub_converter(monkeypatch, fail=False, stderr=""):
    """ebook-convert 探测与子进程全部替身；按 cmd 的目标路径写出旁支文件。"""
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/ebook-convert")
    calls = []

    def fake_run(cmd, **kw):
        calls.append({"cmd": cmd, "kw": kw})
        if not fail:
            Path(cmd[2]).write_bytes(b"converted")
        return subprocess.CompletedProcess(cmd, 1 if fail else 0,
                                           stdout="", stderr=stderr)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    return calls


def test_export_success_keeps_canonical_intact(canonical_book, monkeypatch):
    calls = stub_converter(monkeypatch)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual.epub", format="pdf")))
    assert resp.status_code == 200
    r = body(resp)
    assert r["ok"] is True
    assert r["name"] == "book_bilingual.pdf" and r["format"] == "pdf"
    assert r["size"] == len(b"converted") and "duration_ms" in r
    assert calls[0]["cmd"][:2] == ["/usr/bin/ebook-convert", str(canonical_book)]
    staged = Path(calls[0]["cmd"][2])
    assert staged.suffix == ".pdf" and not staged.parent.exists()
    assert canonical_book.with_suffix(".pdf").read_bytes() == b"converted"
    assert canonical_book.read_bytes() == b"canonical-bytes"


def test_export_calibre_missing(canonical_book, monkeypatch):
    monkeypatch.setattr(server.shutil, "which", lambda name: None)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual.epub", format="mobi")))
    assert resp.status_code == 200                 # 环境问题：结构化返回，不抛 4xx
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "calibre_missing"
    assert not (canonical_book.parent / "book_bilingual.mobi").exists()


def test_export_conversion_failed_cleans_partial(canonical_book, monkeypatch):
    stub_converter(monkeypatch, fail=True, stderr="Error: Cannot convert input file.")
    target = canonical_book.with_suffix(".pdf")
    target.write_bytes(b"previous")
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual.epub", format="pdf")))
    assert resp.status_code == 200                 # 转换失败也是操作结果，不是客户端错误
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "conversion_failed"
    assert "Cannot convert" in r["error"]
    assert target.read_bytes() == b"previous"
    assert Path(r["log_hint"]).is_file()           # 转换日志落盘供排错
    assert canonical_book.read_bytes() == b"canonical-bytes"


@pytest.mark.parametrize("failure", ["partial", "missing", "empty", "timeout", "replace"])
def test_export_retry_preserves_last_good_file(canonical_book, monkeypatch, failure):
    target = canonical_book.with_suffix(".pdf")
    target.write_bytes(b"last good file")
    monkeypatch.setattr(server.shutil, "which", lambda _: "ebook-convert")

    def convert(cmd, **kwargs):
        staged = Path(cmd[2])
        if failure != "missing":
            staged.write_bytes(b"" if failure == "empty" else b"new")
        assert target.read_bytes() == b"last good file"
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, 120)
        return subprocess.CompletedProcess(cmd, int(failure == "partial"))

    monkeypatch.setattr(server.subprocess, "run", convert)
    if failure == "replace":
        def locked(*args):
            raise PermissionError("file in use")
        monkeypatch.setattr(Path, "replace", locked)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=canonical_book.name, format="pdf")))
    assert body(resp)["cause"] == "conversion_failed"
    assert "已保留" in body(resp)["error"]
    assert target.read_bytes() == b"last good file"
    assert not list(target.parent.glob(".export-*"))


def test_export_does_not_replace_other_books_translation(canonical_book, monkeypatch):
    calls = stub_converter(monkeypatch)
    (canonical_book.parent / "book.TXT").write_text("source")
    target = canonical_book.with_suffix(".txt")
    target.write_text("translated")
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=canonical_book.name, format="txt")))
    assert resp.status_code == 409 and not calls
    assert target.read_text() == "translated"


def test_export_rejects_invalid_requests(canonical_book, monkeypatch):
    stub_converter(monkeypatch)
    # temp / preview 文件拒绝转换
    (canonical_book.parent / "book_bilingual_temp.epub").write_bytes(b"x")
    # temp / preview 文件拒绝转换（契约：HTTP 400 + 结构化 body）
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual_temp.epub", format="pdf")))
    assert resp.status_code == 400 and body(resp)["cause"] == "unsupported_conversion"
    # 非法格式 / 同格式 → 400
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual.epub", format="docx")))
    assert resp.status_code == 400 and body(resp)["cause"] == "unsupported_conversion"
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual.epub", format="epub")))
    assert resp.status_code == 400 and body(resp)["cause"] == "unsupported_conversion"
    # 不存在的成品 → 404（仍是结构化 body）
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name="ghost_bilingual.epub", format="pdf")))
    assert resp.status_code == 404 and body(resp)["ok"] is False
    # 排版版可以进入 Calibre 转换；临时排版版仍拒绝。
    layout = canonical_book.parent / "book_bilingual_layout_a1b2c3d4e5f6.epub"
    layout.write_bytes(b"layout")
    monkeypatch.setattr(server.shutil, "which", lambda name: None)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=layout.name, format="azw3")))
    assert resp.status_code == 200 and body(resp)["cause"] == "calibre_missing"
    temp_layout = canonical_book.parent / "book_bilingual_temp_layout_a1b2c3d4e5f6.epub"
    temp_layout.write_bytes(b"temporary layout")
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=temp_layout.name, format="azw3")))
    assert resp.status_code == 400 and body(resp)["cause"] == "unsupported_conversion"


# ---------------------------------------------------------------------------
# /api/outputs 行增量：book / format / canonical / run_id
# ---------------------------------------------------------------------------

def test_outputs_rows_extended(tmp_path, monkeypatch):
    (server.BOOKS_DIR / "book.epub").write_bytes(b"x")
    (server.BOOKS_DIR / "book_bilingual.epub").write_bytes(b"x")
    (server.BOOKS_DIR / "book_bilingual.pdf").write_bytes(b"x")     # 转换产物（源为 epub）
    (server.BOOKS_DIR / "book_bilingual_temp.epub").write_bytes(b"x")
    (server.BOOKS_DIR / "book_bilingual_layout_a1b2c3d4e5f6.epub").write_bytes(b"layout")
    server.upsert_run_entry({
        "run_id": "r20260101-000000-b", "book": str(server.BOOKS_DIR / "book.epub"),
        "book_name": "book.epub", "start_payload": {}, "model_source": "cloud",
        "model_name": "m", "api_style": "openai", "started_by_scheduler": False,
        "status": "completed", "started_at": "2026-01-01 00:00:00",
        "finished_at": "2026-01-01 00:01:00", "exit_code": 0,
        "error_summary": None, "cause": None, "log_path": "",
        "outputs": [{"file": "book_bilingual.epub", "format": "epub", "size": 1}],
    })
    rows = {r["name"]: r for r in asyncio.run(server.outputs())}
    assert rows["book_bilingual.epub"]["canonical"] is True
    assert rows["book_bilingual.epub"]["book"] == "book.epub"
    assert rows["book_bilingual.epub"]["format"] == "epub"
    assert rows["book_bilingual.epub"]["run_id"] == "r20260101-000000-b"
    assert rows["book_bilingual.pdf"]["canonical"] is False       # 转换产物不是正本
    assert rows["book_bilingual.pdf"]["book"] == "book.epub"
    assert rows["book_bilingual.pdf"]["run_id"] is None
    assert rows["book_bilingual_temp.epub"]["canonical"] is False
    assert rows["book_bilingual_temp.epub"]["temp"] is True
    assert rows["book_bilingual_layout_a1b2c3d4e5f6.epub"]["layout"] is True
    assert rows["book_bilingual_layout_a1b2c3d4e5f6.epub"]["canonical"] is False
    # 既有字段保留
    for row in rows.values():
        assert {"name", "size", "mtime", "temp", "preview"} <= set(row)


def test_outputs_canonical_fallback_without_source(tmp_path):
    (server.BOOKS_DIR / "book_bilingual.epub").write_bytes(b"x")   # 源书已删除
    rows = asyncio.run(server.outputs())
    assert rows[0]["canonical"] is True                    # 双语 epub 仍视为正本
    assert rows[0]["book"] == "book.epub"


def test_popen_failure_records_crash(tmp_path, monkeypatch):
    def raise_popen(cmd, **kw):
        raise OSError("python not found")

    monkeypatch.setattr(server.subprocess, "Popen", raise_popen)
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    payload = {"book": "book.epub", "model_source": "cloud", "api_key": KEY,
               "api_base": "http://127.0.0.1:9/v1"}

    async def scenario():
        with pytest.raises(OSError):
            await server.task_start(server.StartPayload(**payload))

    asyncio.run(scenario())
    row = server.load_runs_index()[0]
    assert row["status"] == "failed" and row["cause"] == "crash"
    assert "启动翻译进程失败" in row["error_summary"]
    assert server.TASK.status()["error_summary"] == row["error_summary"]


def test_same_stem_output_ownership_is_stable(canonical_book, monkeypatch):
    books = canonical_book.parent
    (books / "book.txt").write_text("text")
    (books / "book_bilingual.txt").write_text("translation")
    calls = stub_converter(monkeypatch)
    response = asyncio.run(server.outputs_export(server.ExportPayload(
        name="book_bilingual.txt", format="pdf")))
    assert body(response)["ok"]
    rows = {row["name"]: row for row in asyncio.run(server.outputs())}
    for ext in ("txt", "epub"):
        row = rows[f"book_bilingual.{ext}"]
        assert row["canonical"] and row["book"] == f"book.{ext}"
    assert rows["book_bilingual.pdf"]["book"] == "book.txt"
    assert not rows["book_bilingual.pdf"]["canonical"]
    response = asyncio.run(server.outputs_export(server.ExportPayload(
        name=canonical_book.name, format="pdf")))
    assert response.status_code == 409 and len(calls) == 1


def test_progress_restart_restore_and_backup_before_restore(tmp_path, monkeypatch):
    import pickle
    import zipfile

    book = server.BOOKS_DIR / "book.epub"
    cp = server.bin_path_for(book)
    original = pickle.dumps(["one", "two", "three"])
    cp.write_bytes(original)
    temp = server._temp_output(book)
    temp.write_bytes(b"partial")
    settings = {"max_segment_chars": 160, "single_sentence": True, "only_filelist": "c.xhtml",
                "source_language": "en", "glossary": True, "prompt": "Use UK spelling.",
                "api_key": KEY, "api_base": "https://private.example", "proxy": "secret"}
    server.resume_state.remember(book, settings, True, server.resume_state.digest(book))
    state = server.book_progress(book.name)
    assert state["active"] and state["count"] == 3
    assert "api_key" not in state["settings"] and "proxy" not in state["settings"]
    with pytest.raises(HTTPException, match="max_segment_chars"):
        start_and_wait(monkeypatch, tmp_path, resume=True)
    assert cp.read_bytes() == original
    task, cmd = start_and_wait(monkeypatch, tmp_path, resume=False, progress_revision=state["revision"])
    assert "--resume" not in cmd and not temp.exists() and not cp.exists()
    version, = server.load_versions_index()
    assert version["status"] == "progress" and version["count"] == 3
    with zipfile.ZipFile(server._version_path(version)) as z:
        assert z.read("progress.bin") == original and z.read("partial.epub") == b"partial"
        assert b"private.example" not in z.read("progress.json") and KEY.encode() not in z.read("progress.json")
    final = server.BOOKS_DIR / "book_bilingual.epub"
    final.write_bytes(b"new finished version")
    cp.write_bytes(pickle.dumps(["replacement"]))
    server.resume_state.remember(book, {}, True, server.resume_state.digest(book))
    payload = server.SnapshotRequest(book=book.name)
    restored = asyncio.run(server.restore_version(version["version_id"], payload))
    assert restored["backup"]["count"] == 1
    assert cp.read_bytes() == original and temp.read_bytes() == b"partial"
    assert final.read_bytes() == b"new finished version"
    again = server.book_progress(book.name)
    assert again["active"] and again["settings"] == state["settings"]
    _, cmd = start_and_wait(monkeypatch, tmp_path, **again["settings"])
    assert "--resume" in cmd and "c.xhtml" in cmd


def test_progress_failed_backup_and_stale_dialog_preserve_existing_files(tmp_path, monkeypatch):
    book = server.BOOKS_DIR / "work.txt"
    book.write_text("Alpha\nBeta")
    cp = server.bin_path_for(book)
    cp.write_text("甲")
    revision = server.book_progress(book.name)["revision"]
    cp.write_text("甲\n乙")
    with pytest.raises(HTTPException, match="Progress changed"):
        start_and_wait(monkeypatch, tmp_path, book=book.name, restart=True, progress_revision=revision)
    def failed(*args, **kwargs):
        raise OSError("no space")
    monkeypatch.setattr(server, "save_versions_index", failed)
    with pytest.raises(HTTPException, match="Backup failed"):
        start_and_wait(monkeypatch, tmp_path, book=book.name, restart=True)
    assert cp.read_text() == "甲\n乙" and not server.load_versions_index()


def test_progress_source_and_archive_integrity_and_preview(tmp_path, monkeypatch):
    book = server.BOOKS_DIR / "work.txt"
    book.write_text("Alpha\nBeta")
    cp = server.bin_path_for(book)
    cp.write_text("甲")
    start_and_wait(monkeypatch, tmp_path, book=book.name, test=True, restart=True)
    assert cp.read_text() == "甲" and not server.load_versions_index()
    req = server.SnapshotRequest(book=book.name, progress=True, label="initial")
    entry = asyncio.run(server.create_version(req))
    assert entry["label"] == "initial"
    cp.write_text("second")
    book.write_text("New edition")
    with pytest.raises(HTTPException, match="Source has changed"):
        asyncio.run(server.restore_version(entry["version_id"], req))
    book.write_text("Alpha\nBeta")
    path = server._version_path(entry)
    path.write_bytes(b"x" * entry["size"])
    with pytest.raises(HTTPException, match="Invalid progress archive"):
        asyncio.run(server.restore_version(entry["version_id"], req))
    assert cp.read_text() == "second" and len(server.load_versions_index()) == 1


def test_strict_webui_resume_wont_restart_after_source_change(tmp_path, monkeypatch):
    from test_checkpoint_reliability import RecordingModel, build_multi_chapter_epub, EPUBBookLoader

    book = server.BOOKS_DIR / "book.epub"
    build_multi_chapter_epub(book, {"c.xhtml": ["<p>One line.</p>", "<p>Another line.</p>"]})
    loader = EPUBBookLoader(str(book), RecordingModel, "key", False, "simplified chinese",
                            max_segment_chars=160)
    loader.only_filelist = "c.xhtml"
    loader.make_bilingual_book()
    cp = server.bin_path_for(book)
    original = cp.read_bytes()
    state = server.book_progress(book.name)
    assert state["settings"]["max_segment_chars"] == 160
    assert state["settings"]["only_filelist"] == "c.xhtml"
    assert state["settings"]["language"] == "zh-hans"
    build_multi_chapter_epub(book, {"c.xhtml": ["<p>Changed.</p>", "<p>Another line.</p>"]})
    monkeypatch.setenv("BBM_STRICT_RESUME", "1")
    second = EPUBBookLoader(str(book), RecordingModel, "key", True, "simplified chinese",
                            max_segment_chars=160)
    second.only_filelist = "c.xhtml"
    with pytest.raises(ValueError, match="已中止"):
        second.make_bilingual_book()
    assert not second.translate_model.calls and cp.read_bytes() == original


def test_local_resume_detects_model_switch_behind_same_alias(tmp_path, monkeypatch):
    book = server.BOOKS_DIR / "work.txt"
    book.write_text("One\nTwo")
    cp = server.bin_path_for(book)
    cp.write_text("甲")
    settings = {"model_name": "hymt2-local", "local_model_key": "model-a", "model_source": "local"}
    server.resume_state.remember(book, settings, True, server.resume_state.digest(book))
    monkeypatch.setattr(server, "local_model_state", lambda: {"model_key": "model-b"})
    payload = {"book": book.name, "model_name": settings["model_name"], "model_source": "local"}
    with pytest.raises(HTTPException, match="local_model_key"):
        asyncio.run(server.TaskManager().start(payload))
    assert cp.read_text() == "甲"


def test_progress_archive_retention_and_restore_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "VERSIONS_PER_BOOK", 2)
    book = server.BOOKS_DIR / "example.txt"
    book.write_text("One\nTwo\nThree")
    cp = server.bin_path_for(book)
    cp.write_text("甲")
    request = server.SnapshotRequest(book=book.name, progress=True)
    first = asyncio.run(server.create_version(request))
    cp.write_text("甲\n乙")
    asyncio.run(server.create_version(request))
    cp.write_text("replacement")
    backup = asyncio.run(server.restore_version(first["version_id"], request))["backup"]
    assert cp.read_text() == "甲" and backup["count"] == 1
    assert len(server.load_versions_index()) == 2
    assert not (server._versions_root() / first["book_key"] / first["file_name"]).exists()
